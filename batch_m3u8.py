# -*- coding: utf-8 -*-
"""
批量 m3u8 下载（参考 Missav_ChromeTool 思路，去掉 Chrome/页面嗅探依赖）
====================================================================
用法（Windows / 其它平台均可，无需 pip 安装任何第三方库，依赖系统 curl）：

    python batch_m3u8.py urls.txt
    python batch_m3u8.py urls.txt --ffmpeg-path H:\\qiep\\ffmpeg2.exe   # 用本机 ffmpeg 出 mp4
    python batch_m3u8.py urls.txt --max-segments 5        # 每个只下前 5 片，测通流程用

输入文件 urls.txt：一行一个地址，支持两种：
    1) 直接 m3u8 地址      https://surrit.com/xxxx/480p/video.m3u8
    2) 页面地址（自动解析 UUID，无需 google / Chrome）https://thisav2.com/cn/drpt-120
    可选自定义标题：       标题 | https://thisav2.com/cn/drpt-120
    （# 开头或空行忽略）

默认：代理 http://127.0.0.1:10810；质量优先 480p；保存到 H:\\aa00\\0828；
并发：每视频分片并发默认 --workers 50，多个视频并行默认 --parallel 3；
      检测到反爬(分片返回HTML)会自动降并发（降到地板后稳定跑），兼顾速度与稳定。
合并：--ffmpeg-path H:\\qiep\\ffmpeg2.exe 用本地 ffmpeg 转 mp4；否则输出 .ts。
分片保留：默认合并后保留分片目录（便于中断/续传）；加 --cleanup 会在合并后删除分片。
断点续传：已下载分片/成品会自动跳过，重跑只补缺失分片（下载中的分片用 .part 暂存，崩溃不产生半截文件）。
注意：只支持无 AES-128 加密的明文 TS 分片。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urljoin, urlparse

# Windows 控制台可能是 GBK，强制 UTF-8 输出避免 UnicodeEncodeError
if sys.platform == "win32":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
DEFAULT_PROXY = "http://127.0.0.1:10810"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# 探测质量顺序：默认优先 480p，其次 720p，最后 1080p
QUALITIES = ("360p","480p", "854x480", "720p", "1280x720", "1080p", "1920x1080")
DEFAULT_OUTPUT = ""
DEFAULT_PARALLEL = 3
DEFAULT_WORKERS = 50          # 每个视频的分片并发上限（默认 50）
FLOOR_WORKERS = 8             # 反爬降级并发地板（不低于此，避免卡死）
HTML_SNIFF = 32               # 校验分片前多少字节是否 HTML（反爬特征）
UUID_RE = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}")
# surrit 域名直链 UUID（页面里常以 JSON 转义形式出现，\/ 与 / 都匹配）优先
SURRIT_UUID_RE = re.compile(r"surrit\.com[\\/]+([a-f0-9-]{36})[\\/]")
CURL = "curl.exe" if sys.platform == "win32" else "curl"
SEGMENT_RETRIES = 3


# Windows 隐藏控制台窗口标志
_SHOW_CMD_WINDOW = False  # 默认隐藏；GUI 可调用 set_show_cmd_window(True) 打开
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def set_show_cmd_window(show: bool) -> None:
    """设置是否显示 subprocess 的控制台窗口（仅 Windows 有效）。"""
    global _SHOW_CMD_WINDOW
    _SHOW_CMD_WINDOW = show


def _sp_kwargs() -> dict:
    """subprocess.run 的额外 kwargs：隐藏/显示窗口。"""
    if _SHOW_CMD_WINDOW or not sys.platform == "win32":
        return {}
    return {"creationflags": _CREATE_NO_WINDOW}


class DownloadError(Exception):
    pass


def sanitize_title(title: str, max_len: int = 120) -> str:
    """去掉文件名非法字符。"""
    title = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", title).strip(" ._")
    return title[:max_len] or "video"


def curl_base_args(proxy: str | None, max_time: int) -> list[str]:
    args = [
        CURL, "-sS", "--http1.1", "--connect-timeout", "15",
        "--max-time", str(max_time), "-A", USER_AGENT,
    ]
    if proxy:
        args += ["-x", proxy]
    return args


def curl_fetch(url: str, referer: str, proxy: str | None) -> bytes:
    """GET 返回字节。"""
    result = subprocess.run(
        curl_base_args(proxy, 40) + ["-e", referer, url],
        capture_output=True, check=False,
        **_sp_kwargs(),
    )
    if result.returncode != 0 or not result.stdout:
        raise DownloadError(f"GET 失败: {url} -> {result.stderr.decode('utf-8', 'replace')[:200]}")
    return result.stdout


def curl_probe(url: str, referer: str, proxy: str | None) -> bool:
    """探测 m3u8：GET 且内容含 #EXTM3U 才算有效（surrit 对不存在的 key 会返回 200 的 S3 错误 XML）。"""
    try:
        content = curl_fetch(url, referer, proxy)
    except DownloadError:
        return False
    return b"#EXTM3U" in content


# ---------------------------------------------------------------------------
# 解析：页面 → UUID → m3u8
# ---------------------------------------------------------------------------
def extract_uuids(html: str) -> list[str]:
    """按优先级：surrit 直链 UUID > 页面内其它 UUID（去重保序）。"""
    ordered: list[str] = []
    seen: set[str] = set()

    def add(u: str) -> None:
        if u and u not in seen:
            seen.add(u)
            ordered.append(u)

    for m in SURRIT_UUID_RE.finditer(html):
        add(m.group(1))
    for u in UUID_RE.findall(html):
        add(u)
    return ordered


def resolve_m3u8(page_or_m3u8: str, proxy: str | None, referer: str) -> tuple[str, str]:
    """
    输入页面地址或 m3u8 地址，返回 (标题, m3u8_url)。
    页面地址：自动抓 HTML → 提取 UUID → 依次探测质量。
    """
    if ".m3u8" in page_or_m3u8.lower():
        # 直接给 m3u8
        last = urlparse(page_or_m3u8).path.rsplit("/", 1)[-1].replace(".m3u8", "")
        return last or "video", page_or_m3u8

    print(f"  [解析] 抓取页面 {page_or_m3u8}")
    html = curl_fetch(page_or_m3u8, referer, proxy).decode("utf-8", "replace")

    m = re.search(r"<title>([^<]+)</title>", html, re.I)
    title = m.group(1).strip() if m else ""

    uuids = extract_uuids(html)
    if not uuids:
        raise DownloadError(f"页面中未找到 UUID（{page_or_m3u8}）")
    print(f"  [解析] 候选 UUID: {', '.join(uuids[:3])}{' …' if len(uuids) > 3 else ''}")

    for i, uuid in enumerate(uuids, 1):
        for quality in QUALITIES:
            url = f"https://surrit.com/{uuid}/{quality}/video.m3u8"
            if curl_probe(url, referer, proxy):
                print(f"  [解析] 命中 {uuid} @ {quality}")
                if not title:
                    # 回退：用页面 URL 最后一段当标题
                    last = urlparse(page_or_m3u8).path.rstrip("/").rsplit("/", 1)[-1]
                    title = last or uuid
                return title, url
        print(f"  [解析] UUID {uuid} 无可用 m3u8，尝试下一个…")
    raise DownloadError(f"所有候选 UUID 均无可用 m3u8（{page_or_m3u8}）")


# ---------------------------------------------------------------------------
# 下载分片
# ---------------------------------------------------------------------------
def looks_like_html(data: bytes) -> bool:
    """分片内容前若干字节含 HTML 特征 → 判定被反爬劫持。"""
    head = data[:HTML_SNIFF].lstrip().lower()
    return head.startswith((b"<",)) or head.startswith(b"<!doctype") or head.startswith(b"<html")


class AntiBotGate:
    """自适应并发门控：允许有限个分片同时在飞；一旦检测到反爬(HTML)则并发减半，降到地板为止。

    只降不升：避免反复横跳再次触发反爬，保证批量能稳定跑完。
    """

    def __init__(self, start: int, floor: int = FLOOR_WORKERS):
        self.cond = threading.Condition()
        self.max_conc = max(1, start)
        self.floor = max(1, floor)
        self.inflight = 0
        self.downgrades = 0

    def enter(self) -> None:
        with self.cond:
            while self.inflight >= self.max_conc:
                self.cond.wait()
            self.inflight += 1

    def exit_ok(self) -> None:
        with self.cond:
            self.inflight -= 1
            self.cond.notify_all()

    def exit_antibot(self) -> None:
        with self.cond:
            self.inflight -= 1
            self.downgrades += 1
            if self.max_conc > self.floor:
                self.max_conc = max(self.floor, self.max_conc // 2)
            self.cond.notify_all()

    @property
    def current(self) -> int:
        return self.max_conc


def parse_m3u8(content: str) -> list[tuple[float, str]]:
    segs: list[tuple[float, str]] = []
    dur = 0.0
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            dur = float(line.split(":", 1)[1].rstrip(","))
        elif line and not line.startswith("#"):
            segs.append((dur, line))
    return segs


def download_segment(seg_url: str, referer: str, proxy: str | None, dest: Path) -> str:
    """下载单个分片到 dest，返回状态: 'ok' / 'antibot' / 'fail'。

    - 利用 .part 临时文件：完成才改名，中断不产生半截文件，可安全续传。
    - 已存在完整分片(非 .part)则跳过(断点续传核心)。
    - 内容被反爬劫持成 HTML 时返回 'antibot'（并清除残留），供上层降并发重试。
    """
    if dest.exists() and dest.stat().st_size > 0:
        return "ok"
    part = dest.with_name(dest.name + ".part")
    last_err = ""
    for _ in range(SEGMENT_RETRIES):
        r = subprocess.run(
            # --continue-at - : 支持 HTTP Range，中断后可断点续传该分片本身
            curl_base_args(proxy, 60) + ["-C", "-", "-e", referer, "-o", str(part), seg_url],
            capture_output=True, check=False,
            **_sp_kwargs(),
        )
        if r.returncode != 0:
            last_err = r.stderr.decode("utf-8", "replace")[-200:]
            continue
        if not part.exists() or part.stat().st_size <= 0:
            last_err = "空响应"
            continue
        # 内容校验：被反爬劫持成 HTML → 判定 antitbot
        try:
            with open(part, "rb") as f:
                peek = f.read(HTML_SNIFF)
        except OSError:
            peek = b""
        if looks_like_html(peek):
            part.unlink(missing_ok=True)
            return "antibot"
        part.replace(dest)  # 原子改名，完成
        return "ok"
    # 重试仍失败，清除残留 .part
    if part.exists():
        try:
            part.unlink()
        except OSError:
            pass
    raise DownloadError(f"分片下载失败: {seg_url} -> {last_err}")


def download_video(
    title: str,
    m3u8_url: str,
    referer: str,
    output_root: Path,
    proxy: str | None,
    segment_proxy: str | None,
    workers: int,
    max_segments: int | None,
    keep_segments: bool,
    ffmpeg_cmd: str | None,
    progress_callback: callable | None = None,
) -> Path:
    use_ffmpeg = ffmpeg_cmd is not None
    safe = sanitize_title(title)
    print(f"\n=== {safe} ===")
    print(f"  m3u8: {m3u8_url}")

    out = output_root / f"{safe}.{'mp4' if use_ffmpeg else 'ts'}"
    # 视频级断点续传：最终产物已存在且非空 → 直接跳过
    if out.exists() and out.stat().st_size > 0:
        print(f"  已存在，跳过 -> {out}（{out.stat().st_size / 1024 / 1024:.1f} MB）")
        return out

    task_dir = output_root / safe
    index_dir = task_dir / "index"
    index_dir.mkdir(parents=True, exist_ok=True)

    playlist = curl_fetch(m3u8_url, referer, proxy).decode("utf-8", "replace")
    segments = parse_m3u8(playlist)
    if not segments:
        raise DownloadError(f"m3u8 无分片: {m3u8_url}")

    # 检查是否加密（AES-128 分片 concat 无法解密；脚本假设分片为明文 TS）
    if re.search(r"#EXT-X-KEY:METHOD=AES-128", playlist, re.I):
        raise DownloadError("该 m3u8 为 AES-128 加密，当前脚本不支持解密（分片需明文 TS）")

    if max_segments:
        segments = segments[:max_segments]
    total = len(segments)
    print(f"  分片 {total} 个，线程 {workers}，获取代理 {'on' if proxy else 'off'}，分片代理 {'on' if segment_proxy else 'off'}")

    base = m3u8_url.rsplit("/", 1)[0] + "/"
    gate = AntiBotGate(workers)
    done = 0
    failed = 0

    def _download_one(idx: int, seg_url: str) -> str:
        gate.enter()
        try:
            # 分片下载默认不走代理（surrit 视频 CDN 直连更快更稳），需要时用 --segment-proxy
            return download_segment(
                urljoin(base, seg_url), referer, segment_proxy, index_dir / f"{idx:05d}.ts"
            )
        finally:
            pass

    def _run_segments(idxs: list[int], collect_retry: bool) -> list[int]:
        """并行下载分片，返回本轮被反爬拦截的分片索引（collect_retry=True 时收集）。"""
        nonlocal done, failed
        retry: list[int] = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_download_one, i, segments[i][1]): i for i in idxs}
            for fut in as_completed(futs):
                i = futs[fut]
                try:
                    status = fut.result()
                except DownloadError:
                    failed += 1
                    continue
                if status == "antibot":
                    gate.exit_antibot()
                    if collect_retry:
                        retry.append(i)  # 降并发后重试
                    else:
                        failed += 1
                    continue
                gate.exit_ok()
                done += 1
                if progress_callback:
                    progress_callback(done, total)
                if done % 50 == 0 or (done + failed) == total:
                    print(f"  就绪 {done}/{total}，失败 {failed}，并发 {gate.current}", end="\r", flush=True)
        return retry

    anti_retry = _run_segments(list(range(total)), collect_retry=True)
    if anti_retry:
        print(f"\n  检测到反爬，并发降为 {gate.current}，补齐 {len(anti_retry)} 个被拦分片…")
        # 补跑轮（collect_retry=False）：反爬/失败直接计入 failed，done/failed 在内部更新
        _run_segments(anti_retry, collect_retry=False)

    print(f"  就绪 {done}/{total} 分片，失败 {failed}，当前并发 {gate.current}（重跑可续传缺失片）      ")

    # 合并：只合并已成功下载的完整分片（按序）
    ready_list = sorted(index_dir.glob("*.ts"))
    if not ready_list:
        raise DownloadError(f"没有分片可供合并: {safe}")

    # 合并：仅当全部分片就绪才合并（保证产物完整）；有缺失则保留分片供续传
    if failed > 0:
        raise DownloadError(
            f"{failed} 个分片下载失败，已保留 {len(ready_list)} 个完整分片"
            f"（重跑同一命令会自动续传缺失分片后合并）"
        )

    if use_ffmpeg and ffmpeg_cmd:
        list_file = task_dir / "concat.txt"
        list_file.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in ready_list) + "\n",
            encoding="utf-8",
        )
        out = output_root / f"{safe}.mp4"
        r = subprocess.run(
            [
                ffmpeg_cmd, "-y", "-f", "concat", "-safe", "0",
                "-i", str(list_file), "-c", "copy", "-movflags", "+faststart", str(out),
            ],
            capture_output=True, check=False,
            **_sp_kwargs(),
        )
        if r.returncode != 0:
            raise DownloadError(f"ffmpeg 合并失败: {r.stderr.decode('utf-8','replace')[-300:]}")
        final = out
    else:
        out = output_root / f"{safe}.ts"
        with open(out, "wb") as f:
            for p in ready_list:
                f.write(p.read_bytes())
        final = out

    if not keep_segments:
        shutil.rmtree(task_dir, ignore_errors=True)
    print(f"  完成 -> {final}（{final.stat().st_size / 1024 / 1024:.1f} MB）")
    return final


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="批量 m3u8 下载（页面自动解析 UUID / 直接 m3u8）")
    ap.add_argument("list_file", nargs="?", default="urls.txt", help="每行一个地址（默认 urls.txt）")
    ap.add_argument("--output", default=DEFAULT_OUTPUT, help=f"保存目录（默认 {DEFAULT_OUTPUT}）")
    ap.add_argument("--proxy", default=DEFAULT_PROXY, help=f"获取页面/m3u8 用的代理（默认 {DEFAULT_PROXY}）")
    ap.add_argument("--no-proxy", action="store_true", help="获取也不走代理")
    ap.add_argument("--segment-proxy", default=None, help="分片下载用的代理（默认无，即分片直连下载；个别站要求分片也走代理时可指定，如 http://127.0.0.1:10810）")
    ap.add_argument("--referer", default=None, help="全局 Referer（页面地址会自动用页面 origin；直接给 m3u8 时可指定站点 origin）")
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help=f"每个视频的分片并发上限（默认 {DEFAULT_WORKERS}，反爬会自动降级到地板 {FLOOR_WORKERS}）")
    ap.add_argument("--parallel", type=int, default=DEFAULT_PARALLEL, help=f"同时下载几个视频（默认 {DEFAULT_PARALLEL}）")
    ap.add_argument("--max-segments", type=int, default=None, help="每个只下前 N 片，测通流程用")
    ap.add_argument("--cleanup", action="store_true", help="合并成 mp4 后删除分片目录（默认保留分片，便于中断/后续续传）")
    ap.add_argument("--no-ffmpeg", action="store_true", help="即使有 ffmpeg 也输出 .ts")
    ap.add_argument("--ffmpeg-path", default=None, help="ffmpeg 可执行文件/完整路径（如 H:\\qiep\\ffmpeg2.exe；默认用 PATH 里的 ffmpeg）")
    ap.add_argument("--fetch-only", action="store_true", help="只走代理批量解析 urls.txt 的 UUID/m3u8，写入清单文件后退出（不下分片）")
    ap.add_argument("--download-only", action="store_true", help="只按清单文件（默认 .fetched.json）直连下载分片，不再走代理解析")
    ap.add_argument("--fetched-list", default=None, help="fetch-only 生成的清单文件路径（默认 <output>/\\.fetched.json）")
    args = ap.parse_args()

    proxy = None if args.no_proxy else args.proxy
    ffmpeg_cmd: str | None = args.ffmpeg_path or shutil.which("ffmpeg")
    if args.no_ffmpeg:
        ffmpeg_cmd = None
    if ffmpeg_cmd:
        print(f"[ffmpeg] 使用 -> {ffmpeg_cmd}（输出 mp4）")
    else:
        print("[提示] 未指定 ffmpeg -> 输出 .ts（TS 分片直接拼接，多数播放器可播；可用 --ffmpeg-path H:\\qiep\\ffmpeg2.exe 转 mp4）")

    output_root = Path(args.output) if args.output else Path.cwd()
    output_root.mkdir(parents=True, exist_ok=True)
    fetched_list = Path(args.fetched_list) if args.fetched_list else output_root / ".fetched.json"

    def _guess_referer(item_title: str, raw_url: str) -> str:
        """页面地址→页面 origin；直接 m3u8 → --referer 或 m3u8 的 host。"""
        if ".m3u8" in raw_url.lower():
            return args.referer or f"{urlparse(raw_url).scheme}://{urlparse(raw_url).netloc}"
        return f"{urlparse(raw_url).scheme}://{urlparse(raw_url).netloc}"

    # ---------------- 阶段1：仅走代理解析 UUID/m3u8，写入清单 ----------------
    if args.fetch_only:
        if not Path(args.list_file).is_file():
            print(f"找不到列表文件: {args.list_file}")
            return 1
        records: list[dict] = []
        entries: list[tuple[str, str, str]] = []  # (title, raw_url, referer)
        for raw in Path(args.list_file).read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "|" in line:
                t, _, u = line.partition("|")
                entries.append((t.strip(), u.strip(), _guess_referer(t.strip(), u.strip())))
            else:
                entries.append(("", line, _guess_referer("", line)))
        print(f"[fetch] 解析 {len(entries)} 个地址（走代理 {proxy}）…")

        def _resolve(e: tuple[str, str, str]) -> tuple[str, dict]:
            title, raw, referer = e
            rt, m3u8_url = resolve_m3u8(raw, proxy, referer)
            if title:
                rt = title
            return raw, {"title": rt, "raw_url": raw, "referer": referer, "m3u8": m3u8_url}

        okd, failed_n = 0, 0
        with ThreadPoolExecutor(max_workers=args.parallel) as pool:
            futs = {pool.submit(_resolve, e): e for e in entries}
            for fut in as_completed(futs):
                e = futs[fut]
                try:
                    raw, rec = fut.result()
                except Exception as exc:  # noqa: BLE001
                    failed_n += 1
                    print(f"    [X] 解析失败 [{e[1]}]: {exc}")
                    continue
                records.append(rec)
                okd += 1
                print(f"    解析OK [{raw}] → {rec['m3u8']}")
        fetched_list.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[fetch] 完成：成功 {okd} / 失败 {failed_n}，清单已写 {fetched_list}")
        print(f"[fetch] 下一步运行 --download-only 即可全部直连下载（不再走代理）")
        return 0 if failed_n == 0 else 1

    # ---------------- 阶段2 / 直接：下载 ----------------
    list_file = Path(args.list_file)
    tasks: list[tuple[str, str, str, str | None]] = []  # (title, raw_url, referer, m3u8或None)
    if args.download_only:
        if not fetched_list.is_file():
            print(f"清单文件不存在: {fetched_list}（请先运行 --fetch-only）")
            return 1
        for rec in json.loads(fetched_list.read_text(encoding="utf-8")):
            tasks.append((rec.get("title", ""), rec.get("raw_url", ""), rec.get("referer", ""), rec.get("m3u8")))
        if not tasks:
            print(f"清单为空: {fetched_list}")
            return 1
        print(f"[download] 从清单 {fetched_list} 取 {len(tasks)} 个任务，分片直连下载（不走代理）")
    else:
        if not list_file.is_file():
            print(f"找不到列表文件: {list_file}")
            return 1
        for raw in list_file.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "|" in line:
                t, _, u = line.partition("|")
                tasks.append((t.strip(), u.strip(), _guess_referer(t.strip(), u.strip()), None))
            else:
                tasks.append(("", line, _guess_referer("", line), None))
        if not tasks:
            print("列表为空")
            return 1
        print(f"共 {len(tasks)} 个任务，并行 {args.parallel} 个")

    def run_one(item: tuple[str, str, str, str | None]) -> Path:
        title, url, referer, m3u8_url = item
        if m3u8_url is None:
            # 直接模式：边走代理解析边下载（无清单）
            rt, m3u8_url = resolve_m3u8(url, proxy, referer)
            if title:
                rt = title
            title = rt
        return download_video(
            title, m3u8_url, referer, output_root,
            proxy, args.segment_proxy, args.workers, args.max_segments, not args.cleanup, ffmpeg_cmd,
        )

    ok, fail = 0, 0
    with ThreadPoolExecutor(max_workers=args.parallel) as pool:
        futures = {pool.submit(run_one, t): t for t in tasks}
        for fut in as_completed(futures):
            try:
                p = fut.result()
                ok += 1
            except Exception as e:  # noqa: BLE001
                fail += 1
                print(f"[X] 失败 [{futures[fut][1]}]: {e}")

    print(f"\n完成: 成功 {ok} / 失败 {fail}")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
