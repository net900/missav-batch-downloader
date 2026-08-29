# -*- coding: utf-8 -*-
"""
batch_m3u8 可视化界面（PyQt5）
==============================
用法：python batch_m3u8_gui.py
依赖：pip install PyQt5
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import ctypes
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlparse

# 隐藏父进程控制台窗口（仅 Windows）
if sys.platform == "win32":
    try:
        ctypes.windll.user32.ShowWindow(
            ctypes.windll.kernel32.GetConsoleWindow(), 0  # SW_HIDE
        )
    except Exception:
        pass

# ---- 如果系统没有 PyQt5，给出友好提示 ----
try:
    from PyQt5.QtCore import Qt, QThread, pyqtSignal, QSize
    from PyQt5.QtGui import QFont, QIcon, QPalette, QColor, QTextCursor
    from PyQt5.QtWidgets import (
        QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
        QGridLayout, QGroupBox, QLabel, QLineEdit, QSpinBox,
        QCheckBox, QPushButton, QTextEdit, QFileDialog, QMessageBox,
        QTabWidget, QListWidget, QListWidgetItem, QSplitter, QFrame,
        QAbstractItemView, QProgressBar, QComboBox, QPlainTextEdit,
    )
    _HAS_QT = True
except ImportError:
    _HAS_QT = False

# 从同级脚本导入核心函数
try:
    from batch_m3u8 import (
        resolve_m3u8, download_video, DownloadError, sanitize_title,
        DEFAULT_PROXY, DEFAULT_OUTPUT, DEFAULT_PARALLEL, DEFAULT_WORKERS,
        QUALITIES, FLOOR_WORKERS, USER_AGENT, CURL,
        set_show_cmd_window,
    )
except ImportError:
    _HAS_QT = False
    resolve_m3u8 = None
    download_video = None
    DownloadError = Exception
    sanitize_title = lambda s, *a: s
    QUALITIES = ()
    set_show_cmd_window = lambda show: None


# ===================================================================
# 自定义 QPlainTextEdit 重定向 stdout/stderr
# ===================================================================
class StreamRedirector:
    """将 print 输出重定向到 GUI 控件。"""
    def __init__(self, text_edit: QPlainTextEdit):
        self.text_edit = text_edit
        self._buffer = ""

    def write(self, text: str):
        self._buffer += text
        if "\n" in self._buffer:
            lines = self._buffer.split("\n")
            for line in lines[:-1]:
                self.text_edit.appendPlainText(line)
            self._buffer = lines[-1]

    def flush(self):
        if self._buffer:
            self.text_edit.appendPlainText(self._buffer)
            self._buffer = ""


# ===================================================================
# 工作线程（避免阻塞 UI）
# ===================================================================
class FetchWorker(QThread):
    """fetch-only 线程。"""
    log = pyqtSignal(str)
    finished = pyqtSignal(int, str)  # (return_code, summary)

    def __init__(self, entries: list[tuple], proxy: str, parallel: int, output: str):
        super().__init__()
        self.entries = entries
        self.proxy = proxy
        self.parallel = parallel
        self.output = output
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        records: list[dict] = []
        okd = failed_n = 0

        def _resolve(task: tuple[str, str, str]) -> tuple[str, dict]:
            title, raw, referer = task
            rt, m3u8_url = resolve_m3u8(raw, self.proxy, referer)
            if title:
                rt = title
            return raw, {"title": rt, "raw_url": raw, "referer": referer, "m3u8": m3u8_url}

        with ThreadPoolExecutor(max_workers=self.parallel) as pool:
            futs = {pool.submit(_resolve, e): e for e in self.entries}
            for fut in as_completed(futs):
                if self._cancel:
                    self.log.emit("[取消] fetch 被用户中断")
                    self.finished.emit(1, "用户取消")
                    return
                e = futs[fut]
                try:
                    raw, rec = fut.result()
                except Exception as exc:
                    failed_n += 1
                    self.log.emit(f"    [X] 解析失败 [{e[1]}]: {exc}")
                    continue
                records.append(rec)
                okd += 1
                self.log.emit(f"    解析OK [{raw}] → {rec['m3u8']}")
        # 写入清单
        if records:
            out = Path(self.output)
            out.mkdir(parents=True, exist_ok=True)
            fetched = out / ".fetched.json"
            fetched.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
            self.log.emit(f"[fetch] 清单已写入: {fetched}")
        else:
            self.log.emit("[fetch] 无解析成功的记录，未生成清单")
        self.finished.emit(0 if failed_n == 0 else 1, f"成功 {okd} / 失败 {failed_n}")


class DownloadWorker(QThread):
    """下载线程（支持直接下载 或 download-only）。"""
    log = pyqtSignal(str)
    progress = pyqtSignal(int, int)   # (done, total) 总体进度（已完成工作量 / 总工作量）
    finished = pyqtSignal(int, str)   # (return_code, summary)

    def __init__(self, tasks: list[tuple], config: dict):
        super().__init__()
        self.tasks = tasks
        self.config = config
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        ok = fail = 0
        total_videos = len(self.tasks)
        proxy = self.config.get("proxy")
        segment_proxy = self.config.get("segment_proxy")
        workers = self.config.get("workers", DEFAULT_WORKERS)
        max_segments = self.config.get("max_segments")
        keep_segments = self.config.get("keep_segments", True)
        ffmpeg_cmd = self.config.get("ffmpeg_cmd")
        output_root = Path(self.config["output"])

        # 设置窗口显示模式
        show_cmd = self.config.get("show_cmd", False)
        set_show_cmd_window(show_cmd)

        # 全局进度累计
        global_done = 0
        global_total = 0  # 每个视频先估算 1 个工作量（ffmpeg 合并），分片后续累加

        # 第一轮先估算总分片数（用于进度条），同时解析 m3u8
        resolved_tasks = []  # (title, m3u8_url, referer, seg_count_estimate)
        for idx, item in enumerate(self.tasks):
            if self._cancel:
                self.log.emit("[取消] 下载被用户中断")
                self.finished.emit(1, "用户取消")
                return
            title, url, referer, m3u8_url = item
            try:
                if m3u8_url is None:
                    self.log.emit(f"[{idx+1}/{total_videos}] 解析: {url}")
                    rt, m3u8_url = resolve_m3u8(url, proxy, referer)
                    if title:
                        rt = title
                    title = rt
                    self.log.emit(f"  → 片源: {m3u8_url}")
                else:
                    self.log.emit(f"[{idx+1}/{total_videos}] 使用清单中 m3u8: {m3u8_url}")
                resolved_tasks.append((title, m3u8_url, referer))
                # 先加 1 个合并工作量，分片数在 download_video 中通过 progress_callback 获取
                global_total += 1
            except Exception as e:
                fail += 1
                self.log.emit(f"[X] 解析失败 [{url}]: {e}")
                global_done += 1  # 跳过这个视频

        # 更新进度条范围（总分片 + 合并次数）
        self.progress.emit(global_done, global_total)

        # 第二轮下载
        for idx, (title, m3u8_url, referer) in enumerate(resolved_tasks):
            if self._cancel:
                self.log.emit("[取消] 下载被用户中断")
                self.finished.emit(1, "用户取消")
                return
            try:
                self.log.emit(f"[{idx+1}/{total_videos}] 开始下载: {title}")
                seg_added = False  # 是否已把分片数加入 global_total
                def cb(d, t):
                    nonlocal global_total, seg_added
                    if not seg_added and t > 0:
                        global_total += t
                        seg_added = True
                    self.progress.emit(global_done + d, global_total)
                download_video(
                    title, m3u8_url, referer, output_root,
                    proxy, segment_proxy, workers, max_segments, keep_segments, ffmpeg_cmd,
                    progress_callback=cb,
                )
                global_done += 1  # 合并完成也算一个工作量
                self.progress.emit(global_done, global_total)
                ok += 1
                self.log.emit(f"  ✓ 完成: {title}")
            except Exception as e:
                fail += 1
                global_done += 1
                self.progress.emit(global_done, global_total)
                self.log.emit(f"[X] 下载失败 [{title}]: {e}")
        self.finished.emit(0 if fail == 0 else 1, f"成功 {ok} / 失败 {fail}")


# ===================================================================
# 主窗口
# ===================================================================
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("批量 m3u8 下载器 v2.0")
        self.setMinimumSize(1000, 700)

        # 工作线程
        self._worker: FetchWorker | DownloadWorker | None = None

        # 读取配置
        self._config_file = Path(__file__).with_name("gui_config.json")
        self._config = self._load_config()

        self._setup_ui()
        self._connect_signals()
        self._apply_config()

    # ---- 配置持久化 ----
    def _load_config(self) -> dict:
        default = {
            "output": "",
            "proxy": DEFAULT_PROXY,
            "no_proxy": False,
            "segment_proxy": "",
            "referer": "",
            "show_cmd": False,
            "workers": DEFAULT_WORKERS,
            "parallel": DEFAULT_PARALLEL,
            "max_segments": 0,
            "cleanup": False,
            "ffmpeg_path": "",
            "no_ffmpeg": False,
            "quality": "360p",
            "geometry": None,
        }
        if self._config_file.exists():
            try:
                saved = json.loads(self._config_file.read_text("utf-8"))
                default.update(saved)
            except Exception:
                pass
        return default

    def _save_config(self):
        self._config["output"] = self.edit_output.text().strip()
        self._config["proxy"] = self.edit_proxy.text().strip()
        self._config["no_proxy"] = self.chk_no_proxy.isChecked()
        self._config["segment_proxy"] = self.edit_segment_proxy.text().strip()
        self._config["referer"] = self.edit_referer.text().strip()
        self._config["show_cmd"] = self.chk_show_cmd.isChecked()
        self._config["workers"] = self.spin_workers.value()
        self._config["parallel"] = self.spin_parallel.value()
        self._config["max_segments"] = self.spin_max_segments.value()
        self._config["cleanup"] = self.chk_cleanup.isChecked()
        self._config["ffmpeg_path"] = self.edit_ffmpeg.text().strip()
        self._config["no_ffmpeg"] = self.chk_no_ffmpeg.isChecked()
        self._config["quality"] = self.combo_quality.currentText()
        self._config["geometry"] = [self.x(), self.y(), self.width(), self.height()]
        try:
            self._config_file.write_text(
                json.dumps(self._config, ensure_ascii=False, indent=2), "utf-8"
            )
        except Exception:
            pass

    @staticmethod
    def _auto_detect_ffmpeg() -> str | None:
        """自动检测 ffmpeg：收集所有候选路径，逐一验证可用性。"""
        candidates: list[str] = []

        # 1. PATH 中的 ffmpeg
        try:
            r = subprocess.run(
                ["where", "ffmpeg"] if sys.platform == "win32" else ["which", "ffmpeg"],
                capture_output=True, text=True, shell=True, timeout=5,
            )
            if r.returncode == 0 and r.stdout.strip():
                for line in r.stdout.strip().split("\n"):
                    p = line.strip()
                    if p:
                        candidates.append(p)
        except Exception:
            pass

        # 2. 常见路径
        for p in [
            r"H:\qiep\ffmpeg2.exe",
            r"H:\qiep\ffmpeg.exe",
            r"C:\ffmpeg\bin\ffmpeg.exe",
            r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        ]:
            if Path(p).exists() and p not in candidates:
                candidates.append(p)

        # 3. 裸命令兜底
        if "ffmpeg" not in candidates:
            candidates.append("ffmpeg")

        # 逐一验证可用性
        for cand in candidates:
            try:
                r = subprocess.run(
                    [cand, "-version"], capture_output=True, timeout=5,
                )
                if r.returncode == 0:
                    return cand
            except Exception:
                continue
        return None

    def _apply_config(self):
        self.edit_output.setText(self._config.get("output", ""))
        self.edit_proxy.setText(self._config.get("proxy", DEFAULT_PROXY))
        self.chk_no_proxy.setChecked(self._config.get("no_proxy", False))
        self.edit_segment_proxy.setText(self._config.get("segment_proxy", ""))
        self.edit_referer.setText(self._config.get("referer", ""))
        self.chk_show_cmd.setChecked(self._config.get("show_cmd", False))
        self.spin_workers.setValue(self._config.get("workers", DEFAULT_WORKERS))
        self.spin_parallel.setValue(self._config.get("parallel", DEFAULT_PARALLEL))
        self.spin_max_segments.setValue(self._config.get("max_segments", 0))
        self.chk_cleanup.setChecked(self._config.get("cleanup", False))
        # ffmpeg：若配置为空则自动检测，检测到就填入
        ffmpeg_val = self._config.get("ffmpeg_path", "")
        if not ffmpeg_val:
            detected = self._auto_detect_ffmpeg()
            if detected:
                ffmpeg_val = detected
        self.edit_ffmpeg.setText(ffmpeg_val)
        self.chk_no_ffmpeg.setChecked(self._config.get("no_ffmpeg", False))
        q = self._config.get("quality", "360p")
        idx = self.combo_quality.findText(q)
        if idx >= 0:
            self.combo_quality.setCurrentIndex(idx)
        geom = self._config.get("geometry")
        if geom and len(geom) == 4:
            self.setGeometry(*geom)

    # ---- 界面搭建 ----
    def _setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        vbox = QVBoxLayout(central)
        vbox.setSpacing(6)

        # ── 顶部：URL 输入 + 列表 ──
        top_group = QGroupBox("URL 列表")
        top_vbox = QVBoxLayout(top_group)

        url_row = QHBoxLayout()
        btn_add_url = QPushButton("添加 URL")
        btn_add_url.clicked.connect(self._on_add_url)
        btn_del_url = QPushButton("删除选中")
        btn_del_url.clicked.connect(self._on_del_url)
        btn_clear_url = QPushButton("清空")
        btn_clear_url.clicked.connect(self._on_clear_url)
        btn_import = QPushButton("从文件导入…")
        btn_import.clicked.connect(self._on_import_urls)
        btn_save_list = QPushButton("保存列表…")
        btn_save_list.clicked.connect(self._on_save_urls)
        url_row.addWidget(QLabel("单行 URL 或 标题|URL："))
        url_row.addWidget(btn_add_url)
        url_row.addWidget(btn_del_url)
        url_row.addWidget(btn_clear_url)
        url_row.addWidget(btn_import)
        url_row.addWidget(btn_save_list)
        url_row.addStretch()

        self.edit_url = QLineEdit()
        self.edit_url.setPlaceholderText("https://thisav2.com/cn/xxx 或 标题|https://thisav2.com/cn/xxx")
        self.edit_url.returnPressed.connect(self._on_add_url)

        self.list_url = QListWidget()
        self.list_url.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list_url.setAlternatingRowColors(True)
        self.list_url.setMinimumHeight(120)

        top_vbox.addLayout(url_row)
        top_vbox.addWidget(self.edit_url)
        top_vbox.addWidget(self.list_url)
        vbox.addWidget(top_group)

        # ── 中间：选项卡（参数设置 + 日志） ──
        self.tabs = QTabWidget()
        param_tab = self._build_param_tab()
        log_tab = self._build_log_tab()
        self.tabs.addTab(param_tab, "参数设置")
        self.tabs.addTab(log_tab, "运行日志")
        vbox.addWidget(self.tabs, 1)

        # ── 底部：进度条 + 操作按钮 ──
        bottom = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setValue(0)
        bottom.addWidget(self.progress_bar, 1)

        self.btn_fetch = QPushButton("① 仅解析 (fetch)")
        self.btn_fetch.clicked.connect(self._on_fetch_only)
        self.btn_fetch.setStyleSheet("background:#4a90d9; color:white; font-weight:bold; padding:6px 16px;")
        bottom.addWidget(self.btn_fetch)

        self.btn_download = QPushButton("② 仅下载 (download)")
        self.btn_download.clicked.connect(self._on_download_only)
        self.btn_download.setStyleSheet("background:#27ae60; color:white; font-weight:bold; padding:6px 16px;")
        bottom.addWidget(self.btn_download)

        self.btn_start = QPushButton("一键下载（解析+下载）")
        self.btn_start.clicked.connect(self._on_start_all)
        self.btn_start.setStyleSheet("background:#e67e22; color:white; font-weight:bold; padding:6px 16px;")
        bottom.addWidget(self.btn_start)

        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self._on_cancel)
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.setStyleSheet("padding:6px 16px;")
        bottom.addWidget(self.btn_cancel)

        vbox.addLayout(bottom)

    def _build_param_tab(self) -> QWidget:
        tab = QWidget()
        grid = QGridLayout(tab)
        grid.setSpacing(6)

        # 行 0-1: 输出目录
        grid.addWidget(QLabel("输出目录："), 0, 0)
        self.edit_output = QLineEdit()
        grid.addWidget(self.edit_output, 0, 1)
        btn_browse = QPushButton("浏览…")
        btn_browse.clicked.connect(lambda: self._browse_folder(self.edit_output))
        grid.addWidget(btn_browse, 0, 2)

        # 行 1: 代理、质量
        grid.addWidget(QLabel("代理 (获取页面/m3u8)："), 1, 0)
        proxy_row = QHBoxLayout()
        self.edit_proxy = QLineEdit()
        self.edit_proxy.setPlaceholderText("http://127.0.0.1:10810")
        proxy_row.addWidget(self.edit_proxy)
        self.chk_no_proxy = QCheckBox("不用代理")
        proxy_row.addWidget(self.chk_no_proxy)
        grid.addLayout(proxy_row, 1, 1)

        grid.addWidget(QLabel("首选质量："), 1, 2)
        self.combo_quality = QComboBox()
        for q in QUALITIES:
            self.combo_quality.addItem(q)
        self.combo_quality.setCurrentText("360p")
        grid.addWidget(self.combo_quality, 1, 3)

        # 行 2: 分片代理、Referer
        grid.addWidget(QLabel("分片下载代理："), 2, 0)
        self.edit_segment_proxy = QLineEdit()
        self.edit_segment_proxy.setPlaceholderText("留空=直连，个别站需走代理再填")
        grid.addWidget(self.edit_segment_proxy, 2, 1)

        grid.addWidget(QLabel("Referer (选填)："), 2, 2)
        self.edit_referer = QLineEdit()
        self.edit_referer.setPlaceholderText("全局 referer，默认自动")
        grid.addWidget(self.edit_referer, 2, 3)

        # 行 3: 并发参数
        grid.addWidget(QLabel("分片并发 (workers)："), 3, 0)
        self.spin_workers = QSpinBox()
        self.spin_workers.setRange(1, 200)
        self.spin_workers.setValue(DEFAULT_WORKERS)
        grid.addWidget(self.spin_workers, 3, 1)

        grid.addWidget(QLabel("视频并行 (parallel)："), 3, 2)
        self.spin_parallel = QSpinBox()
        self.spin_parallel.setRange(1, 20)
        self.spin_parallel.setValue(DEFAULT_PARALLEL)
        grid.addWidget(self.spin_parallel, 3, 3)

        # 行 4: 限制、保留
        grid.addWidget(QLabel("每视频限分片数："), 4, 0)
        self.spin_max_segments = QSpinBox()
        self.spin_max_segments.setRange(0, 99999)
        self.spin_max_segments.setSpecialValueText("不限")
        self.spin_max_segments.setValue(0)
        grid.addWidget(self.spin_max_segments, 4, 1)

        self.chk_cleanup = QCheckBox("合并后删除分片")
        grid.addWidget(self.chk_cleanup, 4, 2, 1, 2)

        # 行 5: ffmpeg
        grid.addWidget(QLabel("FFmpeg 路径："), 5, 0)
        ffmpeg_row = QHBoxLayout()
        self.edit_ffmpeg = QLineEdit()
        self.edit_ffmpeg.setPlaceholderText("留空自动检测（PATH / H:\\qiep\\ffmpeg2.exe）")
        ffmpeg_row.addWidget(self.edit_ffmpeg)
        btn_ffmpeg_detect = QPushButton("检测")
        btn_ffmpeg_detect.setToolTip("自动检测 ffmpeg 并填入路径")
        btn_ffmpeg_detect.clicked.connect(self._on_detect_ffmpeg)
        ffmpeg_row.addWidget(btn_ffmpeg_detect)
        btn_ffmpeg_browse = QPushButton("选择…")
        btn_ffmpeg_browse.clicked.connect(lambda: self._browse_file(self.edit_ffmpeg, "ffmpeg.exe 或 ffmpeg2.exe"))
        ffmpeg_row.addWidget(btn_ffmpeg_browse)
        self.chk_no_ffmpeg = QCheckBox("不使用 ffmpeg（输出 .ts）")
        ffmpeg_row.addWidget(self.chk_no_ffmpeg)
        grid.addLayout(ffmpeg_row, 5, 1, 1, 3)

        # 行 6: 显示 cmd 窗口 + 清单文件
        grid.addWidget(QLabel("显示 cmd 窗口："), 6, 0)
        self.chk_show_cmd = QCheckBox("显示 curl/ffmpeg 控制台窗口（默认隐藏）")
        grid.addWidget(self.chk_show_cmd, 6, 1)

        grid.addWidget(QLabel("清单文件 (.fetched.json)："), 6, 2)
        self.edit_fetched = QLineEdit()
        self.edit_fetched.setReadOnly(True)
        self.edit_fetched.setPlaceholderText("自动：<输出目录>/.fetched.json")
        grid.addWidget(self.edit_fetched, 6, 3)

        # 行 7: 状态提示
        self.label_status = QLabel("就绪。填入 URL 后点击操作按钮。")
        self.label_status.setStyleSheet("color:#555; font-style:italic;")
        grid.addWidget(self.label_status, 7, 0, 1, 4)

        # 伸缩
        grid.setRowStretch(8, 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        return tab

    def _build_log_tab(self) -> QWidget:
        tab = QWidget()
        vbox = QVBoxLayout(tab)
        vbox.setContentsMargins(0, 0, 0, 0)

        btn_row = QHBoxLayout()
        btn_clear_log = QPushButton("清空日志")
        btn_clear_log.clicked.connect(self._on_clear_log)
        btn_row.addWidget(btn_clear_log)
        btn_row.addStretch()
        vbox.addLayout(btn_row)

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setFont(QFont("Consolas", 10))
        self.log_edit.setMinimumHeight(200)
        vbox.addWidget(self.log_edit)
        return tab

    # ---- 信号连接 ----
    def _connect_signals(self):
        # 输出目录变化时更新清单路径显示
        self.edit_output.textChanged.connect(self._update_fetched_path)
        # Ctrl+Enter 添加 URL
        self.edit_url.returnPressed.connect(self._on_add_url)

    def _resolve_output(self, raw: str) -> Path:
        """输出目录：如果为空则用 exe/脚本所在目录下的 video 文件夹。"""
        raw = raw.strip()
        if raw:
            return Path(raw)
        # 判断是 Nuitka exe 还是普通脚本
        if getattr(sys, 'frozen', False):
            # Nuitka 单文件 exe 中 sys.executable 是 exe 路径
            base = Path(sys.executable).resolve().parent
        else:
            # 普通脚本用 __file__
            base = Path(__file__).resolve().parent
        return base / "video"

    def _update_fetched_path(self):
        p = self._resolve_output("") if not self.edit_output.text().strip() else Path(self.edit_output.text().strip())
        self.edit_fetched.setText(str(p / ".fetched.json"))

    # ---- 辅助方法 ----
    def _browse_folder(self, edit: QLineEdit):
        d = QFileDialog.getExistingDirectory(self, "选择目录", edit.text().strip())
        if d:
            edit.setText(d)

    def _browse_file(self, edit: QLineEdit, title: str = "选择文件"):
        f, _ = QFileDialog.getOpenFileName(self, title, edit.text().strip())
        if f:
            edit.setText(f)

    def _get_urls(self) -> list[str]:
        urls = []
        for i in range(self.list_url.count()):
            urls.append(self.list_url.item(i).text())
        return urls

    def _parse_entries(self) -> list[tuple[str, str, str]]:
        """从列表解析 entries: (title, url, referer)"""
        entries = []
        for raw in self._get_urls():
            line = raw.strip()
            if not line:
                continue
            if "|" in line:
                t, _, u = line.partition("|")
                entries.append((t.strip(), u.strip(), self._guess_referer(u.strip())))
            else:
                entries.append(("", line, self._guess_referer(line)))
        return entries

    def _build_tasks(self) -> list[tuple[str, str, str, str | None]]:
        """从列表构建 tasks: (title, url, referer, m3u8_or_None)"""
        tasks = []
        for raw in self._get_urls():
            line = raw.strip()
            if not line:
                continue
            if "|" in line:
                t, _, u = line.partition("|")
                tasks.append((t.strip(), u.strip(), self._guess_referer(u.strip()), None))
            else:
                tasks.append(("", line, self._guess_referer(line), None))
        return tasks

    @staticmethod
    def _guess_referer(url: str) -> str:
        """从 URL 推导 Referer（和 CLI 的 _guess_referer 一致）。"""
        if ".m3u8" in url.lower():
            return f"{urlparse(url).scheme}://{urlparse(url).netloc}"
        return f"{urlparse(url).scheme}://{urlparse(url).netloc}"

    def _build_config(self) -> dict:
        c = {
            "output": str(self._resolve_output(self.edit_output.text().strip())),
            "proxy": None if self.chk_no_proxy.isChecked() else (self.edit_proxy.text().strip() or None),
            "segment_proxy": self.edit_segment_proxy.text().strip() or None,
            "referer": self.edit_referer.text().strip() or None,
            "show_cmd": self.chk_show_cmd.isChecked(),
            "workers": self.spin_workers.value(),
            "parallel": self.spin_parallel.value(),
            "max_segments": self.spin_max_segments.value() or None,
            "keep_segments": not self.chk_cleanup.isChecked(),
            "ffmpeg_cmd": None if self.chk_no_ffmpeg.isChecked() else (self.edit_ffmpeg.text().strip() or None),
        }
        # 如果 ffmpeg_cmd 仍为空且不勾 no_ffmpeg，自动检测
        if not c["ffmpeg_cmd"] and not self.chk_no_ffmpeg.isChecked():
            detected = self._auto_detect_ffmpeg()
            c["ffmpeg_cmd"] = detected
            if detected:
                self.edit_ffmpeg.setText(detected)
        return c

    def _set_ui_busy(self, busy: bool):
        """切换界面忙/闲状态。"""
        self.btn_fetch.setEnabled(not busy)
        self.btn_download.setEnabled(not busy)
        self.btn_start.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)
        self.edit_url.setEnabled(not busy)
        self.list_url.setEnabled(not busy)
        # 参数设置选项卡在下载时不禁用，用户可以随时查看/修改设置

    def _log(self, text: str):
        self.log_edit.appendPlainText(text)
        # 自动滚动到底部
        cursor = self.log_edit.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.log_edit.setTextCursor(cursor)

    # ---- 信号处理 ----
    def _on_add_url(self):
        raw = self.edit_url.text().strip()
        if raw:
            self.list_url.addItem(raw)
            self.edit_url.clear()

    def _on_del_url(self):
        for item in self.list_url.selectedItems():
            self.list_url.takeItem(self.list_url.row(item))

    def _on_clear_url(self):
        self.list_url.clear()

    def _on_import_urls(self):
        f, _ = QFileDialog.getOpenFileName(self, "导入 URL 列表", "", "文本文件 (*.txt *.urls);;所有文件 (*)")
        if not f:
            return
        try:
            text = Path(f).read_text("utf-8-sig")
        except Exception as e:
            QMessageBox.warning(self, "导入失败", str(e))
            return
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                self.list_url.addItem(line)

    def _on_save_urls(self):
        f, _ = QFileDialog.getSaveFileName(self, "保存 URL 列表", "urls.txt", "文本文件 (*.txt)")
        if not f:
            return
        try:
            Path(f).write_text("\n".join(self._get_urls()), "utf-8")
        except Exception as e:
            QMessageBox.warning(self, "保存失败", str(e))

    def _on_clear_log(self):
        self.log_edit.clear()

    def _on_detect_ffmpeg(self):
        """点击"检测"按钮，自动检测 ffmpeg 并填入输入框。"""
        detected = self._auto_detect_ffmpeg()
        if detected:
            self.edit_ffmpeg.setText(detected)
            self._log(f"[ffmpeg] 检测到: {detected}")
        else:
            QMessageBox.warning(self, "未找到 ffmpeg",
                                "未检测到可用的 ffmpeg，请手动指定路径或勾选【不使用 ffmpeg】。")

    def _on_fetch_only(self):
        entries = self._parse_entries()
        if not entries:
            QMessageBox.information(self, "提示", "URL 列表为空，请先添加 URL。")
            return
        self._start_fetch(entries)

    def _on_download_only(self):
        config = self._build_config()
        out = config["output"]
        fetched = Path(out) / ".fetched.json"
        if not fetched.exists():
            QMessageBox.warning(self, "清单不存在",
                                f"清单文件不存在: {fetched}\n请先运行【① 仅解析 (fetch)】。")
            return
        try:
            records = json.loads(fetched.read_text("utf-8"))
        except Exception as e:
            QMessageBox.warning(self, "清单读取失败", str(e))
            return
        tasks = []
        for rec in records:
            tasks.append((
                rec.get("title", ""),
                rec.get("raw_url", ""),
                rec.get("referer", ""),
                rec.get("m3u8"),
            ))
        if not tasks:
            QMessageBox.information(self, "提示", "清单为空。")
            return
        self._start_download(tasks, config)

    def _on_start_all(self):
        tasks = self._build_tasks()
        if not tasks:
            QMessageBox.information(self, "提示", "URL 列表为空，请先添加 URL。")
            return
        config = self._build_config()
        # 下载前设置窗口显示模式
        set_show_cmd_window(config.get("show_cmd", False))
        self._start_download(tasks, config)

    def _on_cancel(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            # 强制终止（QThread 无法通过标志中断网络请求）
            self._worker.terminate()
            self._worker.wait(3000)
            self._log("[操作] 已终止")
            self.label_status.setText("已取消")
            self._set_ui_busy(False)
            self.progress_bar.setValue(0)

    # ---- 核心流程 ----
    def _start_fetch(self, entries: list[tuple]):
        config = self._build_config()
        proxy = config["proxy"]
        parallel = config.get("parallel", DEFAULT_PARALLEL)

        # 设置窗口显示模式
        set_show_cmd_window(config.get("show_cmd", False))

        # 确保输出目录存在
        out = Path(config["output"])
        out.mkdir(parents=True, exist_ok=True)

        self._set_ui_busy(True)
        self.progress_bar.setRange(0, 0)  # 不确定进度
        self.log_edit.clear()
        self._log(f"[fetch] 开始解析 {len(entries)} 个地址（代理: {proxy}）…\n")

        self._worker = FetchWorker(entries, proxy, parallel, config["output"])
        self._worker.log.connect(self._log)
        self._worker.finished.connect(self._on_fetch_finished)
        self._worker.start()

    def _on_fetch_finished(self, retcode: int, summary: str):
        config = self._build_config()
        out = Path(config["output"])
        fetched = out / ".fetched.json"

        self._log(f"\n[fetch] 完成: {summary}")
        self._log(f"[fetch] 清单文件: {fetched}")
        self._log("[fetch] 下一步：点击【② 仅下载 (download)】或切换到下载页直接下载。\n")

        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self._set_ui_busy(False)
        self.label_status.setText(f"fetch 完成: {summary}")
        self._save_config()

        if retcode != 0:
            QMessageBox.warning(self, "解析完成", f"部分解析失败: {summary}")

    def _start_download(self, tasks: list[tuple], config: dict):
        self._set_ui_busy(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.log_edit.clear()
        self._log(f"[download] 开始下载 {len(tasks)} 个视频…\n")
        self._log(f"  输出目录: {config['output']}")
        self._log(f"  分片代理: {config['segment_proxy'] or '关闭（直连）'}")
        self._log(f"  分片并发: {config['workers']}  视频并行: {config['parallel']}")
        self._log(f"  ffmpeg: {config['ffmpeg_cmd'] or '无（输出 .ts）'}\n")

        self._worker = DownloadWorker(tasks, config)
        self._worker.log.connect(self._log)
        self._worker.progress.connect(self._on_download_progress)
        self._worker.finished.connect(self._on_download_finished)
        self._worker.start()

    def _on_download_progress(self, done: int, total: int):
        """总体进度更新进度条（已完成工作量 / 总工作量）。"""
        if total > 0:
            pct = min(int(done / total * 100), 100)
            self.progress_bar.setValue(pct)
            self.label_status.setText(f"进度: {done}/{total} ({pct}%)")

    def _on_download_finished(self, retcode: int, summary: str):
        self._log(f"\n[download] 完成: {summary}")
        self.progress_bar.setValue(self.progress_bar.maximum())
        self._set_ui_busy(False)
        self.label_status.setText(f"下载完成: {summary}")
        self._save_config()

        if retcode != 0:
            QMessageBox.warning(self, "下载完成", f"部分下载失败: {summary}")

    # ---- 窗口关闭 ----
    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(3000)
        self._save_config()
        super().closeEvent(event)


# ===================================================================
# 入口
# ===================================================================
def main():
    if not _HAS_QT:
        print("错误: 需要 PyQt5。请运行: pip install PyQt5")
        print("或者继续使用命令行 python batch_m3u8.py urls.txt")
        return 1

    # 高 DPI 支持
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    # 暗色风格
    dark_palette = QPalette()
    dark_palette.setColor(QPalette.Window, QColor(45, 45, 48))
    dark_palette.setColor(QPalette.WindowText, QColor(220, 220, 220))
    dark_palette.setColor(QPalette.Base, QColor(30, 30, 30))
    dark_palette.setColor(QPalette.AlternateBase, QColor(45, 45, 48))
    dark_palette.setColor(QPalette.ToolTipBase, QColor(255, 255, 220))
    dark_palette.setColor(QPalette.ToolTipText, QColor(0, 0, 0))
    dark_palette.setColor(QPalette.Text, QColor(220, 220, 220))
    dark_palette.setColor(QPalette.Button, QColor(55, 55, 58))
    dark_palette.setColor(QPalette.ButtonText, QColor(220, 220, 220))
    dark_palette.setColor(QPalette.BrightText, QColor(255, 0, 0))
    dark_palette.setColor(QPalette.Highlight, QColor(74, 144, 217))
    dark_palette.setColor(QPalette.HighlightedText, QColor(255, 255, 255))
    dark_palette.setColor(QPalette.Disabled, QPalette.Text, QColor(100, 100, 100))
    dark_palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(100, 100, 100))
    app.setPalette(dark_palette)

    win = MainWindow()
    win.show()
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())