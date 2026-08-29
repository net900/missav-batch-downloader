English | [Chinese](README.md)

# MissAv Batch Video Downloader

A batch video downloader designed for surrit-based sites (MissAv, ThisAv, etc.), inspired by [Missav_ChromeTool](https://github.com/jeffmkw/Missav_ChromeTool). It removes the Chrome/page-sniffing dependency and provides both CLI and GUI modes.

**Core pain point**: Accessing these sites typically requires a VPN/proxy, but watching videos through a proxy is slow and laggy. This tool uses a **two-phase decoupled download** approach (fetching metadata through the proxy, downloading resources directly), achieving **1400% faster** download speeds compared to proxied streaming.

Provides a **CLI version** (`batch_m3u8.py`, zero dependencies, only needs system curl) and a **GUI version** (`batch_m3u8_gui.py`, PyQt5 graphical interface).

---

## Features

- **Custom quality** — Input page URLs from thisav2 / avsox etc., automatically extract UUIDs and probe available qualities from 360p to 1080p
- **Batch download** — Import URLs from a txt list file, download multiple videos in parallel
- **High concurrency** — Default 50 threads per video for segment downloading, multiple videos in parallel
- **Two-phase separation** — Fetch phase uses proxy, download phase connects directly, saving proxy bandwidth — the download phase is 1400% faster
- **Resume support** — Already downloaded segments and final files are skipped automatically; reruns only fill in missing segments
- **Adaptive anti-bot** — Automatically reduces concurrency when segments return HTML instead of video, running stably without getting IP-banned
- **Visual interface** — PyQt5 GUI with settings, real-time logs, and progress bar
- **Single-file exe** — Can be packaged with Nuitka as a standalone exe, no Python environment needed

---

## Quick Start

### Environment Setup

#### 1. Install Python (required for GUI)

Download Python 3.8+ from [python.org](https://www.python.org/downloads/), and check **"Add Python to PATH"** during installation.

```bash
# Verify installation
python --version
```

#### 2. Install curl (required for CLI)

**Windows**: Download [curl for Windows](https://curl.se/windows/), add the `curl.exe` directory to system PATH.  
**Linux / macOS**: curl is usually pre-installed; verify with `curl --version`.

#### 3. Install ffmpeg (optional, needed for MP4 merging)

Download: https://github.com/FFmpeg/FFmpeg

> **Windows users**: Download `ffmpeg-release-full.7z` from [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) or [BtbN](https://github.com/BtbN/FFmpeg-Builds/releases), extract it, and add the `bin` directory to system PATH.  
> **macOS users**: `brew install ffmpeg`  
> **Linux users**: `apt install ffmpeg` or `yum install ffmpeg`

Verify:

```bash
ffmpeg -version
# Expected output (example):
# ffmpeg version 7.1 ...  ← If you see a version number, it's installed
```

> It's OK to skip ffmpeg — the output will be `.ts` files, which most players (VLC, PotPlayer) can play directly. You only need ffmpeg if you want MP4 format.

#### 4. Install dependencies (required for GUI)

```bash
pip install PyQt5
```

---

### Setup Checklist

| Component | CLI | GUI | Verify Command |
|-----------|-----|-----|----------------|
| Python 3.8+ | - | Required | `python --version` |
| curl | Required | - | `curl --version` |
| ffmpeg (optional) | Recommended | Recommended | `ffmpeg -version` |
| PyQt5 | - | Required | `python -c "import PyQt5"` |

---

### Workflows

#### Method 1: One Command (Beginner-friendly)

```bash
# Prepare urls.txt (one URL per line)
echo https://thisav2.com/cn/dsod-069 > urls.txt

# One command: fetch (via proxy) + download (direct)
python batch_m3u8.py urls.txt
```

```mermaid
flowchart LR
    A[Prepare urls.txt] --> B[Run script<br>python batch_m3u8.py urls.txt]
    B --> C[Auto-fetch<br>via proxy]
    C --> D[Auto-download<br>direct]
    D --> E[Output MP4/TS]
    style C fill:#4a90d9,color:#fff
    style D fill:#50b86c,color:#fff
```

#### Method 2: Two-Phase (Recommended, more control)

```bash
# Step 1: Fetch only — get m3u8 URLs via proxy
python batch_m3u8.py urls.txt --fetch-only

# Step 2: Download only — pull segments directly (proxy can be off)
python batch_m3u8.py urls.txt --download-only
```

```mermaid
flowchart LR
    subgraph Step 1[Step 1: --fetch-only · via Proxy]
        A[urls.txt] --> B[Batch fetch pages]
        B --> C[.fetched.json<br>manifest]
    end
    subgraph Step 2[Step 2: --download-only · Direct]
        D[.fetched.json] --> E[Batch download segments]
        E --> F[MP4/TS files]
    end
    C -.->|disconnect proxy<br>before step 2| D
    style B fill:#4a90d9,color:#fff
    style E fill:#50b86c,color:#fff
```

#### Method 3: GUI

```bash
python batch_m3u8_gui.py
```

Steps:

1. **Add URL** — Enter a URL, click "Add" or paste into the list
2. **Set parameters** — Switch to the "Settings" tab, configure proxy, quality, concurrency, etc.
3. Choose operation mode:
   - **① Fetch Only** — Batch fetch UUIDs/m3u8 via proxy
   - **② Download Only** — Read manifest and download segments directly
   - **③ All** — Fetch + download in one step
4. Click "Start", the log panel shows real-time progress

![GUI Preview](GUI.PNG)

```mermaid
flowchart TD
    A[Launch GUI] --> B[Enter URLs]
    B --> C[Set proxy/quality/concurrency]
    C --> D{Choose mode}
    D -->|All| E[Fetch+Download<br>fully automatic]
    D -->|Fetch Only| F[Fetch m3u8 via proxy]
    D -->|Download Only| G[Download segments direct]
    E --> H[Output files]
    F --> H
    G --> H
    style E fill:#4a90d9,color:#fff
    style F fill:#f0a030,color:#fff
    style G fill:#50b86c,color:#fff
```

---

### Package as exe (Optional)

```bash
pip install nuitka
python -m nuitka --standalone --onefile --enable-plugin=pyqt5 --windows-console-mode=disable --output-dir=dist batch_m3u8_gui.py
```

The resulting `dist/batch_m3u8_gui.exe` runs standalone, no Python environment required.

---

## Usage Guide

### CLI Arguments

| Argument | Description |
|----------|-------------|
| `list_file` | URL list file, defaults to `urls.txt` |
| `--output <dir>` | Output directory |
| `--proxy <url>` | Proxy address, defaults to `http://127.0.0.1:10810` |
| `--no-proxy` | Don't use proxy even for page fetching |
| `--segment-proxy <url>` | Proxy for segment downloads (default: direct) |
| `--referer <url>` | Global Referer header |
| `--workers <N>` | Segment concurrency per video, default 50 |
| `--parallel <N>` | Number of videos to download simultaneously, default 3 |
| `--max-segments <N>` | Only download first N segments per video (for testing) |
| `--cleanup` | Delete segment directory after merging |
| `--ffmpeg-path <path>` | Specify ffmpeg path |
| `--no-ffmpeg` | Force output as .ts |
| `--fetch-only` | Only fetch metadata via proxy, write to manifest file |
| `--download-only` | Only download directly from manifest |
| `--fetched-list <path>` | Manifest file path |

### urls.txt Format

```
# Page URLs (auto-parsed)
https://thisav2.com/cn/dsod-069
https://thisav2.com/cn/dass-909

# Custom title
DSOD-069 Super HD | https://thisav2.com/cn/dsod-069

# Direct m3u8 URL (skip parsing)
https://surrit.com/xxx-uuid/480p/video.m3u8
```

---

## Technical Architecture

### Data Flow Overview

```mermaid
flowchart LR
    subgraph Input Layer
        A1[urls.txt] --> A2["Parse line<br>title|URL"]
        A3[GUI URL list] --> A2
    end

    subgraph Fetch Layer[Fetch Layer · via Proxy]
        B1[curl_fetch<br>GET page HTML] --> B2[extract_uuids<br>regex UUID]
        B2 --> B3[curl_probe<br>probe qualities]
        B3 --> B4{Hit?}
        B4 -->|yes| B5[return title + m3u8_url]
        B4 -->|no| B6[next UUID]
        B6 --> B3
    end

    subgraph Persistence Layer
        C1[.fetched.json<br>manifest]
        C1 --- C2["{title, raw_url, referer, m3u8}"]
    end

    subgraph Download Layer[Download Layer · Direct]
        D1[parse_m3u8<br>segment list] --> D2[download_segment<br>concurrent download]
        D2 --> D3{AntiBotGate<br>adaptive control}
        D3 -->|segment OK| D4[indexed segments<br>00000.ts ...]
        D3 -->|returns HTML| D5[reduce concurrency + retry]
        D4 --> D6{all segments ready?}
        D6 -->|no| D2
        D6 -->|yes| D7[merge]
    end

    subgraph Output Layer
        E1[ffmpeg concat] --> E2[MP4]
        E3[binary concat] --> E4[TS]
    end

    A2 -->|via proxy| B1
    B5 -->|write| C1
    C1 -->|read| D1
    D7 --> E1
    D7 --> E3
```

### Module Data Flow Details

#### 1. Parsing Phase: URL → UUID → m3u8

```
Input: https://thisav2.com/cn/dsod-069
                    │
                    ▼  curl_fetch(via proxy)
         GET page HTML (~200KB)
                    │
                    ▼  extract_uuids()
         Regex match surrit\.com\/[UUID]
                    │
                    ▼  curl_probe(via proxy)
         Probe each quality for m3u8 availability
         360p → 480p → 720p → 1080p
                    │
                    ▼
         Output: ("DASS-909", "https://surrit.com/.../480p/video.m3u8")
```

**Key function chain**:
- `curl_fetch(url, referer, proxy)` → `subprocess.run(["curl", "-x", proxy, "-e", referer, url])` → returns HTML bytes
- `extract_uuids(html)` → first searches for `surrit\.com\/[UUID]` (direct links preferred), then all UUID patterns in the page → deduplicates while preserving order
- `curl_probe(url, referer, proxy)` → `curl_fetch` + checks if response contains `#EXTM3U` marker → confirms the m3u8 quality is valid
- `resolve_m3u8(page_url, proxy, referer)` → combines the above three steps, returns `(title, m3u8_url)`

#### 2. Download Phase: m3u8 → Segments → Merge

```
Input: https://surrit.com/.../480p/video.m3u8
                    │
                    ▼  curl_fetch(via proxy to get playlist)
         Parse m3u8 text, extract segment URL list
         e.g. 241 segments: video0.jpeg ... video240.jpeg
                    │
                    ▼  ThreadPoolExecutor(max_workers=50)
         Concurrent download of segments, each segment:

         ┌─────────────────────────────────────┐
         │  download_segment(seg_url, referer) │
         │     │                                │
         │     ├─ Already exists? → skip        │
         │     ├─ Download to .part temp file   │
         │     ├─ Content check (first 32 bytes)│
         │     │   ├─ Is HTML → return "antibot"│
         │     │   └─ Is TS   → atomic rename   │
         │     └─ Return "ok"                   │
         └─────────────────────────────────────┘
                    │
                    ▼  AntiBotGate concurrency control
         Detects "antibot" → halves concurrency, retries
         Stabilizes at floor concurrency 8
                    │
                    ▼  Merge
         ┌─ Has ffmpeg? ─→ ffmpeg concat → MP4
         └─ No ffmpeg?  ─→ Binary concatenation → TS
```

**Key function chain**:
- `parse_m3u8(content)` → parses `#EXTINF` duration + segment URL line by line → returns `[(dur, url), ...]`
- `download_segment(seg_url, referer, proxy, dest)` → curl download to `.part` → HTML check → atomic rename → returns status
- `download_video(...)` → orchestrates the full flow: get playlist → download all segments → merge → cleanup

#### 3. Two-Phase Decoupled Design

```mermaid
flowchart LR
    subgraph Phase 1[Phase 1: --fetch-only · via Proxy]
        A1[urls.txt] --> A2[Batch fetch]
        A2 --> A3[.fetched.json]
    end

    subgraph Phase 2[Phase 2: --download-only · Direct]
        B1[.fetched.json] --> B2[Batch download]
        B2 --> B3[MP4/TS files]
    end

    A3 -.->|proxy off<br>direct download| B1
```

**Separation principle**:
- Phase 1 needs a proxy to access thisav2.com for page HTML, extracting UUIDs and m3u8 URLs
- Phase 2 reads the manifest file and downloads segments directly from the surrit.com CDN, no proxy needed
- The `.fetched.json` manifest file bridges the two phases, containing:

```json
[
    {
        "title": "DASS-909 A Massage Therapist Sent...",
        "raw_url": "https://thisav2.com/cn/dass-909",
        "referer": "https://thisav2.com",
        "m3u8": "https://surrit.com/99a460ef-.../480p/video.m3u8"
    }
]
```

### Core Module Reference

| Module | File | Input | Output | Uses Proxy |
|--------|------|-------|--------|------------|
| `curl_fetch` | batch_m3u8.py | URL + Referer + proxy | HTML bytes | Yes |
| `extract_uuids` | batch_m3u8.py | HTML text | UUID list | - |
| `curl_probe` | batch_m3u8.py | m3u8 URL + Referer + proxy | bool (valid) | Yes |
| `resolve_m3u8` | batch_m3u8.py | Page URL | (title, m3u8_url) | Yes |
| `parse_m3u8` | batch_m3u8.py | m3u8 text | Segment list | - |
| `download_segment` | batch_m3u8.py | Segment URL + Referer | Status (ok/antibot) | No |
| `AntiBotGate` | batch_m3u8.py | Initial concurrency | Adaptive concurrency control | - |
| `download_video` | batch_m3u8.py | m3u8 URL + params | Final file path | No |
| `FetchWorker` | batch_m3u8_gui.py | URL list + proxy | Manifest file | Yes |
| `DownloadWorker` | batch_m3u8_gui.py | Manifest data + config | Download complete | No |

---

## Design Principles

### Technical Reference

This project's core approach is inspired by [Missav_ChromeTool](https://github.com/jeffmkw/Missav_ChromeTool):

- **Missav_ChromeTool** uses the Chrome DevTools Protocol to sniff page requests, intercept m3u8 URLs, then download — it depends on Chrome
- **This project's improvement**: Removes the Chrome dependency, directly HTTP GETs the page HTML, extracts UUIDs via regex, then probes for available m3u8 qualities using curl — zero browser dependency

### Two-Phase Separation Principle

This is the core design of the project. Understanding it explains why downloads can be 1400% faster than using a proxy.

#### Background: surrit CDN Characteristics

```
┌─────────────────────────────────────────────────────┐
│                  User's Network                       │
│                                                       │
│    ┌─────────────────────┐     ┌─────────────────┐   │
│    │  thisav2.com (page)  │     │ surrit.com (video)│   │
│    │  Needs proxy to     │     │  Directly         │   │
│    │  access             │     │  accessible       │   │
│    └──────────┬──────────┘     └────────┬────────┘   │
│               │ Blocked                 │ Direct      │
│               ▼                         ▼             │
│          ┌──────────┐           ┌──────────────┐      │
│          │  Proxy    │           │  CDN Edge     │      │
│          │  Server   │           │  (accessible) │      │
│          └──────────┘           └──────────────┘      │
└─────────────────────────────────────────────────────┘
```

Key finding: **surrit.com's video CDN servers are directly accessible from domestic networks without a proxy.** However, thisav2.com and other page servers are blocked and require a proxy to fetch HTML content.

#### Traditional vs Two-Phase Approach

**Traditional approach (everything through proxy)**:

```
Fetch page  ──proxy──> thisav2.com  ✓
Download m3u8 ──proxy──> surrit.com   ✓ (but slower)
Download segments ──proxy──> CDN      ✓ (but extremely slow, all video traffic through proxy)
```

All video traffic goes through the proxy server, which has limited bandwidth (typically 10~50 Mbps), resulting in very slow download speeds and consuming proxy traffic.

**Two-phase approach (this tool)**:

```
Phase 1 (via proxy):
  Fetch page ──proxy──> thisav2.com  → Extract UUID → Probe m3u8
  Write manifest file .fetched.json

Phase 2 (direct):
  Read manifest ──direct──> surrit.com CDN  → Download hundreds of segments
  Direct speed = your actual bandwidth (typically 100~1000 Mbps)
```

Video segment downloads bypass the proxy entirely, using your broadband directly. The speed depends on your ISP bandwidth, not the proxy server's. Measured on a 100Mbps connection: ~5 Mbps via proxy vs ~70 Mbps direct — an **~14x improvement**.

#### Data Flow Comparison

```
Full proxy:
  [Your PC] --proxy--> [Proxy server (10Mbps)] --slow--> [surrit CDN]
  Download speed ≈ 1~5 MB/s

Two-phase direct:
  [Your PC] --direct--> [surrit CDN (domestically accessible)]
  Download speed ≈ 10~70 MB/s (depends on your broadband)
```

### Why Segments Can Be Downloaded Directly

This can be broken down into two levels:

**1. DNS Resolution**

```
thisav2.com    → DNS poisoned/blocked → needs proxy resolution
surrit.com     → DNS resolves normally → direct access works
```

Using `nslookup surrit.com`, the domain resolves correctly to CDN node IP addresses (typically CloudFront or similar CDN IP ranges) on domestic DNS servers.

**2. Protocol Level**

```
Page request: Needs specific Cookie/Session → proxy maintains the session
m3u8 request: Needs correct Referer → script sets it automatically
Segment request: Pure HTTP Range request → no additional authentication
```

Video segments are downloaded via HTTP Range requests. As long as the Referer is correct, the CDN returns video data without needing extra authentication cookies.

### Anti-Bot Mechanism & Adaptive Degradation

```python
# AntiBotGate core logic (pseudocode)
class AntiBotGate:
    def __init__(self, start_workers):
        self.max_conc = start_workers  # Initial concurrency 50
        self.floor = 8                 # Floor concurrency 8

    def exit_antibot(self):
        # Anti-bot detected: halve concurrency, but not below floor
        self.max_conc = max(self.floor, self.max_conc // 2)
```

When concurrency is too high, the surrit CDN returns HTML pages (instead of TS video streams) for some segment requests. The script detects anti-bot interception by checking whether the first 32 bytes of the response contain HTML markers. Once detected, it immediately halves concurrency until it stabilizes at the floor value (8 threads). This "only decrease, never increase" strategy avoids frequent fluctuations that could re-trigger anti-bot measures.

### Resume Support Implementation

```python
# Download flow
part = dest.with_name(dest.name + ".part")
# Download to .part temporary file
subprocess.run([... , "-o", str(part), seg_url])
# Atomic rename on completion
part.replace(dest)
```

- Each segment is first downloaded to a `.part` temporary file
- On completion, it's atomically renamed (`os.replace`), so a crash never leaves a half-written file
- Existing segments are skipped on rerun (`if dest.exists()`)
- Final output files (MP4/TS) are also skipped if they already exist, providing video-level resume

---

## FAQ

### Q: Downloaded segments contain HTML instead of video?

The target site has anti-bot protection. The built-in AntiBotGate automatically detects this and reduces concurrency. If it's still severe, manually lower the `--workers` value (e.g., `--workers 8`).

### Q: The download was interrupted halfway. Do I need to start over?

No. The script supports resume:
- Already downloaded complete segments are skipped automatically
- In-progress segments are saved as `.part` files — a crash won't leave half-files
- Rerunning the same command automatically fills in missing segments then merges

### Q: The parser says "no available m3u8"?

- Check if the proxy is working (default `http://127.0.0.1:10810`)
- Confirm the page URL contains a surrit UUID
- Some sites may have region restrictions; try switching proxy nodes

### Q: GUI version throws `No module named PyQt5`?

```bash
pip install PyQt5
```

### Q: The packaged exe can't find video files?

The exe automatically creates a `video` folder in the same directory as the exe. You can also specify an output directory manually in the GUI.

### Q: I checked "Show cmd window" but still don't see it?

"Show cmd window" controls the console window for curl/ffmpeg subprocesses. The GUI's own console window is hidden by default; to show it, run with `python` instead of `pythonw`.

### Q: The merged MP4 won't play?

- Confirm the segments are plain TS streams (AES-128 encryption is not supported)
- Confirm ffmpeg is working properly (check with `ffmpeg -version`)
- Try `--no-ffmpeg` to output a .ts file — many players can play it directly

---

## License

MIT License

Copyright (c) 2026

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.