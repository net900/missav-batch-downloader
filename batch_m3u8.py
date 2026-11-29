# -*- coding: utf-8 -*-
"""
批量 m3u8 下载（参考 Missav_ChromeTool 思路，去掉 Chrome/页面嗅探依赖）
====================================================================
用法（Windows / 其它平台均可，无需 pip 安装任何第三方库）：

    python batch_m3u8.py urls.txt
    python batch_m3u8.py urls.txt --ffmpeg-path H:\\qiep\\ffmpeg2.exe   # 用本机 ffmpeg 出 mp4
    python batch_m3u8.py urls.txt --max-segments 5        # 每个只下前 5 片，测通流程用

输入文件 urls.txt：一行一个地址，支持两种：
    1) 直接 m3u8 地址      https://surrit.com/xxxx/480p/video.m3u8
    2) 页面地址（自动解析 UUID，无需 google / Chrome）https://thisav2.com/cn/drpt-120
    可选自定义标题：       标题 | https://thisav2.com/cn/drpt-120
    （# 开头或空行忽略）

默认：代理 http://127.0.0.1:10810；质量优先 360p；保存到当前目录；
流程：默认两阶段——先走代理把 urls.txt 里所有页面解析成 m3u8 并写入清单，
      再直连（不走代理）批量下载分片；分片被 403 时可加 --segment-proxy 改走代理；
      也可分步执行：--fetch-only 只解析出清单，--download-only 只按清单下载分片；
并发：每视频分片并发默认 --workers 50，多个视频并行默认 --parallel 3；
合并：--ffmpeg-path 用本地 ffmpeg 转 mp4；否则输出 .ts。
分片保留：默认合并后保留分片目录（便于中断/续传）；加 --cleanup 会在合并后删除分片。
断点续传：已下载分片/成品会自动跳过，重跑只补缺失分片（下载中的分片用 .part 暂存）。
重试：分片失败会立即多轮补下（--max-rounds，默认 5 轮），每轮自动降并发规避反爬；
      始终失败且 URL 以 .jpeg 结尾的分片会按占位条目跳过（不影响合并）。
域名回退：surrit 分片被 403 时可用 --segment-host c.surrit.com 直连备用域名。
注意：只支持无 AES-128 加密的明文 TS 分片；分片一律按序号存为 .ts（扩展名不可信，
      例如 c.surrit.com 的分片名为 .jpeg 但内容是 MPEG-TS）。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import threading
import urllib.error
import urllib.request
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
# 探测质量顺序：默认优先 360p，其次 480p / 720p / 1080p
QUALITIES = ("360p", "480p", "854x480", "720p", "1280x720", "1080p", "1920x1080")
# 解析 m3u8 的候选域名：surrit.com 失败时回退 c.surrit.com（新片常见）
HOSTS = ("surrit.com", "c.surrit.com")
DEFAULT_OUTPUT = ""
DEFAULT_PARALLEL = 3
DEFAULT_WORKERS = 50          # 每个视频的分片并发上限（默认 50）
DEFAULT_MAX_ROUNDS = 5        # 分片失败后的补下轮数（失败立即重试）
FLOOR_WORKERS = 4             # 反爬降级并发地板
HTML_SNIFF = 32               # 校验分片前多少字节是否 HTML（反爬特征）
TS_SYNC = 0x47                # MPEG-TS 同步字节
UUID_RE = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}")
# surrit 域名直链 UUID（页面里常以 JSON 转义形式出现，\/ 与 / 都匹配）优先
SURRIT_UUID_RE = re.compile(r"surrit\.com[\\/]+([a-f0-9-]{36})[\\/]")
SEGMENT_RETRIES = 3
# 兼容旧接口（GUI 仍在 import 该常量）；分片下载已改用 urllib，不再依赖 curl
CURL = "curl.exe" if sys.platform == "win32" else "curl"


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


# ---------------------------------------------------------------------------
# HTTP（urllib，线程安全；不再为每个分片起 curl 进程）
# ---------------------------------------------------------------------------
def http_get(url: str, referer: str, proxy: str | None, timeout: int = 40,
             retries: int = 1) -> tuple[int, bytes]:
    """GET 返回 (状态码, 内容)。403/404 等 HTTP 错误也返回状态码而不是抛异常。"""
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Referer": referer})
    last_exc: Exception | None = None
    for _ in range(retries + 1):
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, b""
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            time.sleep(1)
    raise DownloadError(f"GET 失败: {url} -> {last_exc}")


def curl_fetch(url: str, referer: str, proxy: str | None) -> bytes:
    """兼容旧接口：GET 返回字节（非 2xx 视为失败）。"""
    code, data = http_get(url, referer, proxy, retries=1)
    if code != 200 or not data:
        raise DownloadError(f"GET 失败: {url} -> HTTP {code}")
    return data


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
        for host in HOSTS:
            for quality in QUALITIES:
                url = f"https://{host}/{uuid}/{quality}/video.m3u8"
                if curl_probe(url, referer, proxy):
                    print(f"  [解析] 命中 {uuid} @ {host}/{quality}")
                    if not title:
                        # 回退：用页面 URL 最后一段当标题
                        last = urlparse(page_or_m3u8).path.rstrip("/").rsplit("/", 1)[-1]
                        title = last or uuid
                    return title, url
            # 部分新片只提供 master playlist
            master = f"https://{host}/{uuid}/playlist.m3u8"
            if curl_probe(master, referer, proxy):
                print(f"  [解析] 命中 master playlist {uuid} @ {host}")
                if not title:
                    last = urlparse(page_or_m3u8).path.rstrip("/").rsplit("/", 1)[-1]
                    title = last or uuid
                return title, master
        print(f"  [解析] UUID {uuid} 无可用 m3u8，尝试下一个…")
    raise DownloadError(f"所有候选 UUID 均无可用 m3u8（{page_or_m3u8}）")


# ---------------------------------------------------------------------------
# 下载分片
# ---------------------------------------------------------------------------
def looks_like_html(data: bytes) -> bool:
    """分片内容前若干字节含 HTML 特征 → 判定被反爬劫持。"""
    head = data[:HTML_SNIFF].lstrip().lower()
    return head.startswith(b"<") or head.startswith(b"<!doctype") or head.startswith(b"<html")


def looks_like_ts(data: bytes) -> bool:
    """MPEG-TS 分片以 0x47 同步字节开头（扩展名不可信：.jpeg 也可能是真分片）。"""
    return bool(data) and data[0] == TS_SYNC


class AntiBotGate:
    """自适应并发门控：允许有限个分片同时在飞；一旦检测到反爬(HTML/403)则并发减半，降到地板为止。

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


def pick_variant(master_playlist: str, master_url: str) -> str | None:
    """从 master playlist 里按 QUALITIES 优先级选一个子清单 URL。"""
    variants: list[str] = []
    lines = master_playlist.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith("#EXT-X-STREAM-INF"):
            for nxt in lines[i + 1:]:
                nxt = nxt.strip()
                if nxt and not nxt.startswith("#"):
                    variants.append(urljoin(master_url, nxt))
                    break
    if not variants:
        return None
    for quality in QUALITIES:
        for v in variants:
            if quality in v:
                return v
    return variants[0]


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


def is_placeholder(name: str) -> bool:
    """surrit 的 .jpeg 条目多为预览占位（固定 403）；失败时可按占位跳过。"""
    return name.lower().split("?")[0].endswith(".jpeg")


def download_segment(seg_url: str, referer: str, proxy: str | None, dest: Path) -> str:
    """下载单个分片到 dest，返回状态: 'ok' / 'antibot' / 'forbidden' / 'fail'。

    - 利用 .part 临时文件：完成才改名，中断不产生半截文件，可安全续传。
    - 已存在完整分片(非 .part)则跳过(断点续传核心)。
    - 不校验扩展名，只校验内容是否 MPEG-TS；HTML 判定被反爬。
    """
    if dest.exists() and dest.stat().st_size > 0:
        return "ok"
    part = dest.with_name(dest.name + ".part")
    last_status = "fail"
    for _ in range(SEGMENT_RETRIES):
        try:
            code, data = http_get(seg_url, referer, proxy, timeout=60)
        except DownloadError:
            last_status = "fail"
            time.sleep(1)
            continue
        if code == 403:
            last_status = "forbidden"
            time.sleep(2)
            continue
        if code != 200 or not data:
            last_status = "fail"
            time.sleep(1)
            continue
        if looks_like_html(data):
            last_status = "antibot"
            break
        if not looks_like_ts(data):
            last_status = "fail"
            continue
        part.write_bytes(data)
        part.replace(dest)  # 原子改名，完成
        return "ok"
    part.unlink(missing_ok=True)
    return last_status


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
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    segment_host: str | None = None,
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
    if "#EXT-X-STREAM-INF" in playlist:
        variant = pick_variant(playlist, m3u8_url)
        if variant:
            print(f"  [master] 选择子清单 -> {variant}")
            m3u8_url = variant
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
    if segment_host:
        # 备用域名：surrit.com 直连被 403 时可切 c.surrit.com
        parsed = urlparse(base)
        base = f"{parsed.scheme}://{segment_host}{parsed.path or '/'}"
    gate = AntiBotGate(workers)
    done = 0
    failed = 0
    state_lock = threading.Lock()

    def _download_one(idx: int, seg_url: str) -> str:
        gate.enter()
        try:
            return download_segment(urljoin(base, seg_url), referer, segment_proxy,
                                    index_dir / f"{idx:05d}.ts")
        finally:
            pass

    def _run_segments(idxs: list[int]) -> list[int]:
        """并行下载给定分片，返回仍未成功的索引列表（本轮内已即时重试）。"""
        nonlocal done, failed
        retry: list[int] = []
        if not idxs:
            return retry
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_download_one, i, segments[i][1]): i for i in idxs}
            for fut in as_completed(futs):
                i = futs[fut]
                try:
                    status = fut.result()
                except DownloadError:
                    status = "fail"
                if status == "ok":
                    gate.exit_ok()
                    with state_lock:
                        done += 1
                        if progress_callback:
                            progress_callback(done, total)
                        if done % 50 == 0 or done + failed == total:
                            print(f"  就绪 {done}/{total}，失败 {failed}，并发 {gate.current}", end="\r", flush=True)
                else:
                    if status == "antibot":
                        gate.exit_antibot()
                    else:
                        gate.exit_ok()
                    retry.append(i)
        return retry

    # 第一轮：全量下载
    pending = _run_segments(list(range(total)))
    # 后续轮：失败分片立即补下（不等待、不退出；并发随反爬自动下降）
    round_no = 1
    while pending and round_no < max_rounds:
        round_no += 1
        print(f"\n  第 {round_no}/{max_rounds} 轮补下 {len(pending)} 个缺失分片（并发 {gate.current}）…")
        pending = _run_segments(pending)

    if pending:
        print(f"\n  仍有 {len(pending)} 个分片未成功，判定占位/放弃…")
        hard_fail: list[int] = []
        skipped_placeholder: list[int] = []
        for i in pending:
            if is_placeholder(segments[i][1]):
                skipped_placeholder.append(i)
            else:
                hard_fail.append(i)
        if skipped_placeholder:
            print(f"  已跳过 .jpeg 占位分片 {len(skipped_placeholder)} 个（索引 {skipped_placeholder[:10]}…）")
            with state_lock:
                done += len(skipped_placeholder)
        if hard_fail:
            failed = len(hard_fail)
            raise DownloadError(
                f"{failed} 个分片下载失败，已保留 {len(list(index_dir.glob('*.ts')))} 个完整分片"
                f"（重跑同一命令会自动续传缺失分片后合并）"
            )

    print(f"  就绪 {done}/{total} 分片，失败 {failed}，当前并发 {gate.current}（重跑可续传缺失片）      ")

    # 合并：只合并已成功下载的完整分片（按序）
    ready_list = sorted(index_dir.glob("*.ts"))
    if not ready_list:
        raise DownloadError(f"没有分片可供合并: {safe}")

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
    ap.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS, help=f"分片失败后的补下轮数（默认 {DEFAULT_MAX_ROUNDS}，失败立即重试）")
    ap.add_argument("--segment-host", default=None, help="分片域名回退，如 c.surrit.com（surrit.com 直连 403 时使用）")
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

    # ---------------- 默认两阶段：先走代理抓全部 m3u8，再直连下载分片 ----------------
    list_file = Path(args.list_file)

    def _read_entries() -> list[tuple[str, str, str]]:
        entries: list[tuple[str, str, str]] = []
        if not list_file.is_file():
            print(f"找不到列表文件: {list_file}")
            return entries
        for raw in list_file.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "|" in line:
                t, _, u = line.partition("|")
                entries.append((t.strip(), u.strip(), _guess_referer(t.strip(), u.strip())))
            else:
                entries.append(("", line, _guess_referer("", line)))
        return entries

    def _fetch_stage(entries: list[tuple[str, str, str]]) -> tuple[list[dict], int]:
        """阶段1：走代理解析页面/m3u8，返回清单记录。"""

        def _resolve(e: tuple[str, str, str]) -> dict:
            title, raw, referer = e
            rt, m3u8_url = resolve_m3u8(raw, proxy, referer)
            if title:
                rt = title
            return {"title": rt, "raw_url": raw, "referer": referer, "m3u8": m3u8_url}

        recs: list[dict] = []
        failed_n = 0
        with ThreadPoolExecutor(max_workers=args.parallel) as pool:
            futs = {pool.submit(_resolve, e): e for e in entries}
            for fut in as_completed(futs):
                e = futs[fut]
                try:
                    rec = fut.result()
                except Exception as exc:  # noqa: BLE001
                    failed_n += 1
                    print(f"    [X] 解析失败 [{e[1]}]: {exc}")
                    continue
                recs.append(rec)
                print(f"    解析OK [{e[1]}] → {rec['m3u8']}")
        fetched_list.write_text(json.dumps(recs, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[fetch] 完成：成功 {len(recs)} / 失败 {failed_n}，清单已写 {fetched_list}")
        return recs, 0 if failed_n == 0 else 1

    # ---------------- 阶段2：按清单下载分片（默认直连，不走代理） ----------------
    records: list[dict] = []
    exit_code = 0
    if args.download_only:
        if not fetched_list.is_file():
            print(f"清单文件不存在: {fetched_list}（请先运行 --fetch-only）")
            return 1
        records = json.loads(fetched_list.read_text(encoding="utf-8"))
        if not records:
            print(f"清单为空: {fetched_list}")
            return 1
        print(f"[download] 从清单 {fetched_list} 取 {len(records)} 个任务，分片{'走代理' if args.segment_proxy else '直连'}")
    else:
        entries = _read_entries()
        if not entries:
            print("列表为空")
            return 1
        print(f"[fetch] 解析 {len(entries)} 个地址（走代理 {proxy}）…")
        records, exit_code = _fetch_stage(entries)
        if args.fetch_only:
            print("[fetch] 下一步运行 --download-only 即可全部直连下载（不再走代理）")
            return exit_code
        if not records:
            return exit_code
        print(f"[download] 开始下载 {len(records)} 个视频，分片{'走代理' if args.segment_proxy else '直连'}")

    def run_one(rec: dict) -> Path:
        return download_video(
            rec.get("title", ""), rec.get("m3u8"), rec.get("referer", ""), output_root,
            proxy, args.segment_proxy, args.workers, args.max_segments, not args.cleanup, ffmpeg_cmd,
            max_rounds=args.max_rounds, segment_host=args.segment_host,
        )

    ok, fail = 0, 0
    with ThreadPoolExecutor(max_workers=args.parallel) as pool:
        futures = {pool.submit(run_one, r): r for r in records}
        for fut in as_completed(futures):
            try:
                fut.result()
                ok += 1
            except Exception as e:  # noqa: BLE001
                fail += 1
                print(f"[X] 失败 [{futures[fut].get('raw_url')}]: {e}")

    print(f"\n完成: 成功 {ok} / 失败 {fail}")
    return 0 if fail == 0 and exit_code == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
