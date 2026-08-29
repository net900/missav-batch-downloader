[English](README_EN.md) | 中文

# MissAv视频批量下载器

一款专为 surrit 系站点（MissAv、ThisAv 等）设计的批量视频下载工具，参考了 [Missav_ChromeTool](https://github.com/jeffmkw/Missav_ChromeTool) 的思路，去掉 Chrome/页面嗅探依赖，实现纯命令行与 GUI 双模式。

**核心痛点**：访问该类网站通常需要梯子，但挂梯子看视频加载慢、卡顿。本程序采用**双阶段分离下载**（片源获取用梯子，下载资源不走梯子），实测下载速度比挂梯子在线观看快 **1400%**。

提供**命令行版**（`batch_m3u8.py`，零依赖，仅需系统 curl）和**可视化界面版**（`batch_m3u8_gui.py`，PyQt5 图形界面），满足不同使用习惯。

---

## 功能特性

- **自定义分辨率** — 输入 thisav2 / avsox 等页面地址，自动提取 UUID 并探测 360p~1080p 可用质量
- **批量下载** — 支持 txt 列表文件批量导入，多个视频并行下载
- **高并发加速** — 每视频默认 50 线程并发下载分片，多个视频并行
- **双阶段分离** — 解析阶段走代理，下载阶段直连，节省代理流量，重点是下载阶段不走代理速度快 1400%
- **断点续传** — 已下载分片和成品自动跳过，重跑只补缺失分片
- **自适应反爬** — 检测到分片返回 HTML 时自动降并发，稳定跑完不封 IP
- **可视化界面** — PyQt5 图形界面，参数设置、实时日志、进度条一应俱全
- **单文件 exe** — 可用 Nuitka 打包为独立 exe，无需 Python 环境

---

## 快速开始

### 环境准备

#### 1. 安装 Python（GUI 版需要）

从 [python.org](https://www.python.org/downloads/) 下载安装 Python 3.8+，安装时勾选 **"Add Python to PATH"**。

```bash
# 验证安装
python --version
```

#### 2. 安装 curl（命令行版需要）

**Windows**：下载 [curl for Windows](https://curl.se/windows/)，将 `curl.exe` 所在目录加入系统 PATH。  
**Linux / macOS**：系统通常自带，用 `curl --version` 验证。

#### 3. 安装 ffmpeg（可选，合并 MP4 用）

下载地址：https://github.com/FFmpeg/FFmpeg

> **Windows 用户**：从 [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) 或 [BtbN](https://github.com/BtbN/FFmpeg-Builds/releases) 下载 `ffmpeg-release-full.7z`，解压后将 `bin` 目录加入系统 PATH。  
> **macOS 用户**：`brew install ffmpeg`  
> **Linux 用户**：`apt install ffmpeg` 或 `yum install ffmpeg`

验证安装：

```bash
ffmpeg -version
# 输出类似：
# ffmpeg version 7.1 ...  ← 看到版本号说明安装成功
```

> 不装 ffmpeg 也能用，最终输出为 `.ts` 文件，大多数播放器（VLC、PotPlayer）可直接播放。如需 MP4 格式则必须安装 ffmpeg 并确保 `ffmpeg` 命令在 PATH 中。

#### 4. 安装依赖（GUI 版需要）

```bash
pip install PyQt5
```

---

### 环境准备检查清单

| 组件 | 命令行版 | GUI 版 | 验证命令 |
|------|---------|--------|---------|
| Python 3.8+ | - | 必须 | `python --version` |
| curl | 必须 | - | `curl --version` |
| ffmpeg（可选） | 推荐 | 推荐 | `ffmpeg -version` |
| PyQt5 | - | 必须 | `python -c "import PyQt5"` |

---

### 操作流程

#### 方式一：一条命令完成（新手推荐）

```bash
# 准备 urls.txt（每行一个地址）
echo https://thisav2.com/cn/dsod-069 > urls.txt

# 一条命令：解析（走代理）+ 下载（直连）
python batch_m3u8.py urls.txt
```

```mermaid
flowchart LR
    A[准备 urls.txt] --> B[运行脚本<br>python batch_m3u8.py urls.txt]
    B --> C[自动解析<br>走代理]
    C --> D[自动下载<br>直连]
    D --> E[输出 MP4/TS]
    style C fill:#4a90d9,color:#fff
    style D fill:#50b86c,color:#fff
```

#### 方式二：两步分离（推荐，可控性高）

```bash
# 步骤1：仅解析，走代理获取 m3u8 地址
python batch_m3u8.py urls.txt --fetch-only

# 步骤2：仅下载，直连拉取分片（断开代理也不影响）
python batch_m3u8.py urls.txt --download-only
```

```mermaid
flowchart LR
    subgraph 步骤1[步骤1: --fetch-only · 走代理]
        A[urls.txt] --> B[批量解析页面]
        B --> C[.fetched.json<br>清单文件]
    end
    subgraph 步骤2[步骤2: --download-only · 直连]
        D[.fetched.json] --> E[批量下载分片]
        E --> F[MP4/TS文件]
    end
    C -.->|断开代理后<br>再执行步骤2| D
    style B fill:#4a90d9,color:#fff
    style E fill:#50b86c,color:#fff
```

#### 方式三：GUI 图形界面

```bash
python batch_m3u8_gui.py
```

操作步骤：

1. **添加 URL** — 输入框输入地址，点击"添加"或直接粘贴到列表
2. **设置参数** — 切换到"参数设置"选项卡，配置代理、分辨率、并发数等
3. 选择操作方式：
   - **① 仅解析** — 走代理批量获取 UUID/m3u8
   - **② 仅下载** — 读清单直连下载分片
   - **③ 全部** — 解析 + 下载一次性完成
4. 点击"开始"，日志面板实时显示进度

![GUI 界面预览](GUI.PNG)

```mermaid
flowchart TD
    A[启动 GUI] --> B[输入 URL 地址]
    B --> C[设置代理/分辨率/并发]
    C --> D{选择操作}
    D -->|全部| E[解析+下载<br>全自动]
    D -->|仅解析| F[走代理获取 m3u8]
    D -->|仅下载| G[直连下载分片]
    E --> H[输出文件]
    F --> H
    G --> H
    style E fill:#4a90d9,color:#fff
    style F fill:#f0a030,color:#fff
    style G fill:#50b86c,color:#fff
```

---

### 打包 exe（可选）

```bash
pip install nuitka
python -m nuitka --standalone --onefile --enable-plugin=pyqt5 --windows-console-mode=disable --output-dir=dist batch_m3u8_gui.py
```

打包后 `dist/batch_m3u8_gui.exe` 可直接运行，无需 Python 环境。

---

## 使用指南

### 命令行参数

| 参数 | 说明 |
|------|------|
| `list_file` | 地址列表文件，默认 `urls.txt` |
| `--output <dir>` | 保存目录 |
| `--proxy <url>` | 代理地址，默认 `http://127.0.0.1:10810` |
| `--proxy <url>` | 代理地址，默认 `http://127.0.0.1:10810` |
| `--no-proxy` | 获取页面也不走代理 |
| `--segment-proxy <url>` | 分片下载代理（默认直连） |
| `--referer <url>` | 全局 Referer |
| `--workers <N>` | 每视频分片并发数，默认 50 |
| `--parallel <N>` | 同时下载几个视频，默认 3 |
| `--max-segments <N>` | 每视频只下前 N 个分片（测试用） |
| `--cleanup` | 合并后删除分片目录 |
| `--ffmpeg-path <path>` | 指定 ffmpeg 路径 |
| `--no-ffmpeg` | 强制输出 .ts |
| `--fetch-only` | 仅走代理解析，写入清单文件 |
| `--download-only` | 仅按清单直连下载 |
| `--fetched-list <path>` | 清单文件路径 |

### urls.txt 格式

```
# 页面地址（自动解析）
https://thisav2.com/cn/dsod-069
https://thisav2.com/cn/dass-909

# 自定义标题
DSOD-069 超清版 | https://thisav2.com/cn/dsod-069

# 直接 m3u8 地址（跳过解析）
https://surrit.com/xxx-uuid/480p/video.m3u8
```

---

## 技术架构

### 数据流全景

```mermaid
flowchart LR
    subgraph 输入层
        A1[urls.txt] --> A2["逐行解析<br>标题|URL"]
        A3[GUI 地址列表] --> A2
    end

    subgraph 解析层[解析层 · 走代理]
        B1[curl_fetch<br>GET 页面HTML] --> B2[extract_uuids<br>正则提取UUID]
        B2 --> B3[curl_probe<br>逐质量探测m3u8]
        B3 --> B4{命中?}
        B4 -->|是| B5[返回 title + m3u8_url]
        B4 -->|否| B6[下一个UUID]
        B6 --> B3
    end

    subgraph 持久层[持久层]
        C1[.fetched.json<br>清单文件]
        C1 --- C2["{title, raw_url, referer, m3u8}"]
    end

    subgraph 下载层[下载层 · 直连]
        D1[parse_m3u8<br>解析分片列表] --> D2[download_segment<br>多线程并发下载]
        D2 --> D3{AntiBotGate<br>自适应并发控制}
        D3 -->|分片正常| D4[索引分片<br>00000.ts ...]
        D3 -->|返回HTML| D5[降并发 + 重试]
        D4 --> D6{全部分片就绪?}
        D6 -->|否| D2
        D6 -->|是| D7[合并]
    end

    subgraph 输出层
        E1[ffmpeg concat] --> E2[MP4]
        E3[二进制拼接] --> E4[TS]
    end

    A2 -->|走代理| B1
    B5 -->|写入| C1
    C1 -->|读取| D1
    D7 --> E1
    D7 --> E3
```

### 模块数据流详解

#### 1. 解析阶段：URL → UUID → m3u8

```
输入: https://thisav2.com/cn/dsod-069
                    │
                    ▼  curl_fetch(走代理)
         GET 页面 HTML（约 200KB）
                    │
                    ▼  extract_uuids()
         正则匹配 surrit\.com\/[UUID]
                    │
                    ▼  curl_probe(走代理)
         逐质量探测 m3u8 是否存在
         360p → 480p → 720p → 1080p
                    │
                    ▼
         输出: ("DASS-909", "https://surrit.com/.../480p/video.m3u8")
```

**关键函数链**：
- `curl_fetch(url, referer, proxy)` → `subprocess.run(["curl", "-x", proxy, "-e", referer, url])` → 返回 HTML 字节
- `extract_uuids(html)` → 先搜 `surrit\.com\/[UUID]`（直链优先），再搜页面中所有 UUID 模式 → 去重保序
- `curl_probe(url, referer, proxy)` → `curl_fetch` + 检查响应是否含 `#EXTM3U` 标记 → 确认该质量的 m3u8 有效
- `resolve_m3u8(page_url, proxy, referer)` → 组合上述三步，返回 `(title, m3u8_url)`

#### 2. 下载阶段：m3u8 → 分片 → 合并

```
输入: https://surrit.com/.../480p/video.m3u8
                    │
                    ▼  curl_fetch(走代理获取 playlist)
         解析 m3u8 文本，提取分片 URL 列表
         例如 241 个分片: video0.jpeg ... video240.jpeg
                    │
                    ▼  ThreadPoolExecutor(max_workers=50)
         并发下载分片，每个分片：

         ┌─────────────────────────────────────┐
         │  download_segment(seg_url, referer) │
         │     │                                │
         │     ├─ 已存在? → 跳过(断点续传)       │
         │     ├─ 下载到 .part 临时文件          │
         │     ├─ 内容校验(前32字节是否HTML)     │
         │     │   ├─ 是HTML → 返回"antibot"    │
         │     │   └─ 是TS   → 原子改名 .ts     │
         │     └─ 返回 "ok"                     │
         └─────────────────────────────────────┘
                    │
                    ▼  AntiBotGate 并发控制
         检测到"antibot" → 并发减半，重试
         稳定到地板并发 8 后继续跑
                    │
                    ▼  合并
         ┌─ 有 ffmpeg? ─→ ffmpeg concat → MP4
         └─ 无 ffmpeg? ─→ 二进制拼接 → TS
```

**关键函数链**：
- `parse_m3u8(content)` → 逐行解析 `#EXTINF` 时长 + 分片 URL → 返回 `[(dur, url), ...]`
- `download_segment(seg_url, referer, proxy, dest)` → curl 下载到 `.part` → 校验 HTML → 原子改名 → 返回状态
- `download_video(...)` → 编排完整流程：获取 playlist → 下载全部分片 → 合并 → 清理

#### 3. 双阶段分离设计

```mermaid
flowchart LR
    subgraph 阶段1[阶段1: --fetch-only · 走代理]
        A1[urls.txt] --> A2[批量解析]
        A2 --> A3[.fetched.json]
    end

    subgraph 阶段2[阶段2: --download-only · 直连]
        B1[.fetched.json] --> B2[批量下载]
        B2 --> B3[MP4/TS文件]
    end

    A3 -.->|代理断开后<br>直连下载| B1
```

**分离原理**：
- 阶段1 需要代理访问 thisav2.com 获取页面 HTML，从中提取 UUID 和 m3u8 地址
- 阶段2 读清单文件，直连 surrit.com CDN 下载分片，不需要代理
- 中间通过 `.fetched.json` 清单文件衔接，文件内容包括：

```json
[
    {
        "title": "DASS-909 一名被派来的按摩师...",
        "raw_url": "https://thisav2.com/cn/dass-909",
        "referer": "https://thisav2.com",
        "m3u8": "https://surrit.com/99a460ef-.../480p/video.m3u8"
    }
]
```

### 核心模块对照

| 模块 | 文件名 | 输入 | 输出 | 走代理 |
|------|--------|------|------|--------|
| `curl_fetch` | batch_m3u8.py | URL + Referer + proxy | HTML 字节 | 是 |
| `extract_uuids` | batch_m3u8.py | HTML 文本 | UUID 列表 | - |
| `curl_probe` | batch_m3u8.py | m3u8 URL + Referer + proxy | bool（是否有效） | 是 |
| `resolve_m3u8` | batch_m3u8.py | 页面 URL | (标题, m3u8_url) | 是 |
| `parse_m3u8` | batch_m3u8.py | m3u8 文本 | 分片列表 | - |
| `download_segment` | batch_m3u8.py | 分片 URL + Referer | 状态(ok/antibot) | 否 |
| `AntiBotGate` | batch_m3u8.py | 初始并发数 | 自适应并发控制 | - |
| `download_video` | batch_m3u8.py | m3u8 URL + 参数 | 最终文件路径 | 否 |
| `FetchWorker` | batch_m3u8_gui.py | URL 列表 + 代理 | 清单文件 | 是 |
| `DownloadWorker` | batch_m3u8_gui.py | 清单数据 + 配置 | 下载完成 | 否 |

---

## 设计原理

### 技术参考

本项目的核心思路参考了 [Missav_ChromeTool](https://github.com/jeffmkw/Missav_ChromeTool)：

- **Missav_ChromeTool** 通过 Chrome DevTools Protocol 嗅探页面请求，拦截 m3u8 地址后下载，依赖 Chrome 浏览器
- **本项目的改进**：去掉 Chrome 依赖，直接 HTTP GET 页面 HTML 后正则提取 UUID，再通过 curl 探测可用 m3u8 质量，实现零浏览器依赖

### 双阶段分离原理

这是本项目最核心的设计，理解它就能理解为什么下载可以比挂梯子快 1400%。

#### 背景：surrit CDN 的特性

```
┌─────────────────────────────────────────────────────┐
│                    用户网络环境                        │
│                                                       │
│    ┌─────────────────────┐     ┌─────────────────┐   │
│    │  thisav2.com (页面)  │     │ surrit.com (视频) │   │
│    │  需要梯子才能访问    │     │  国内可直接访问   │   │
│    └──────────┬──────────┘     └────────┬────────┘   │
│               │ 被墙                    │ 直连可达     │
│               ▼                         ▼             │
│          ┌──────────┐           ┌──────────────┐      │
│          │  代理服务器 │           │  CDN 边缘节点  │      │
│          │ (梯子)    │           │  (国内可访问)  │      │
│          └──────────┘           └──────────────┘      │
└─────────────────────────────────────────────────────┘
```

关键发现：**surrit.com 的视频 CDN 服务器在国内网络环境下可以直接访问，不需要梯子。** 而 thisav2.com 等页面服务器被墙，需要梯子才能获取 HTML 内容。

#### 传统方案 vs 双阶段方案

**传统方案（全程走梯子）**：

```
获取页面 ──梯子──> thisav2.com  ✓
下载m3u8 ──梯子──> surrit.com   ✓ （但慢了）
下载分片 ──梯子──> CDN          ✓ （但极慢，视频流量全走梯子）
```

视频流量全部经过代理服务器中转，代理服务器带宽有限（通常 10~50 Mbps），导致下载速度极慢，且消耗代理流量。

**双阶段方案（本程序）**：

```
阶段1（走代理）：
  获取页面 ──梯子──> thisav2.com  → 提取 UUID → 探测 m3u8
  写入清单文件 .fetched.json

阶段2（直连）：
  读清单 ──直连──> surrit.com CDN  → 下载数百个分片
  直连速度 = 你的真实带宽（通常 100~1000 Mbps）
```

视频分片下载完全不经过代理，直接走你的宽带，速度取决于你的 ISP 带宽而不是代理服务器的带宽。实测 100Mbps 宽带下，挂梯子下载速度约 5 Mbps，直连可达 70 Mbps，提升约 **14 倍**。

#### 数据流对比

```
全程走代理：
  [你的电脑] --代理--> [梯子服务器(10Mbps)] --慢--> [surrit CDN]
  下载速度 ≈ 1~5 MB/s

双阶段直连：
  [你的电脑] --直连--> [surrit CDN (国内可达)]
  下载速度 ≈ 10~70 MB/s（取决于你的宽带）
```

### 为什么分片可以直连

这个问题可以拆解为两个层面：

**1. 域名解析层面**

```
thisav2.com    → DNS 被污染/阻断 → 需要代理解析
surrit.com     → DNS 正常解析  → 直连可达
```

通过 `nslookup surrit.com` 验证，该域名在国内 DNS 服务器上能正确解析到 CDN 节点的 IP 地址（通常为 CloudFront 或类似 CDN 的 IP 段）。

**2. 协议层面**

```
页面请求：需要特定 Cookie/Session → 梯子维持的会话
m3u8 请求：需要正确 Referer → 脚本自动设置
分片请求：纯 HTTP Range 请求 → 无额外鉴权
```

视频分片通过 HTTP Range 请求下载，只要 Referer 正确，CDN 就会返回视频数据，无需额外的认证 Cookie。

### 反爬机制与自适应降级

```python
# AntiBotGate 核心逻辑（伪代码）
class AntiBotGate:
    def __init__(self, start_workers):
        self.max_conc = start_workers  # 初始并发 50
        self.floor = 8                 # 地板并发 8

    def exit_antibot(self):
        # 检测到反爬：并发减半，但不低于地板
        self.max_conc = max(self.floor, self.max_conc // 2)
```

当并发过高时，surrit CDN 会对部分分片请求返回 HTML 页面（而非 TS 视频流）。脚本通过检测响应内容的前 32 字节是否包含 HTML 特征来判断是否被反爬拦截。一旦检测到，立即降并发（减半），直到稳定在地板值（8 线程）。这种"只降不升"的策略避免了频繁波动再次触发反爬。

### 断点续传实现

```python
# 下载流程
part = dest.with_name(dest.name + ".part")
# 下载到 .part 临时文件
subprocess.run([... , "-o", str(part), seg_url])
# 完成后原子改名
part.replace(dest)
```

- 每个分片先下载到 `.part` 临时文件
- 下载完成后原子改名（`os.replace`），崩溃不产生半截文件
- 重跑时已存在的分片自动跳过（`if dest.exists()`）
- 最终产物（MP4/TS）已存在也跳过，实现视频级续传

---

## 常见问题

### Q: 下载的分片内容是 HTML 而不是视频？

目标站有反爬机制。脚本内置 AntiBotGate 会自动检测并降并发。如果仍然严重，可以手动降低 `--workers` 值（如 `--workers 8`）。

### Q: 下载到一半中断了，需要重新开始吗？

不需要。脚本支持断点续传：
- 已下载的完整分片自动跳过
- 下载中的分片以 `.part` 暂存，崩溃不产生半截文件
- 重跑同一命令会自动补齐缺失分片后合并

### Q: 解析时说"无可用 m3u8"？

- 确认代理是否可用（默认 `http://127.0.0.1:10810`）
- 确认页面地址是否包含 surrit UUID
- 部分站点可能限制了地区访问，切换代理节点试试

### Q: GUI 版启动报错 `No module named PyQt5`？

```bash
pip install PyQt5
```

### Q: 打包后的 exe 找不到视频文件？

exe 会自动在 exe 同级目录创建 `video` 文件夹。也可以在 GUI 中手动指定输出目录。

### Q: 勾选了"显示 cmd 窗口"还是看不到？

"显示 cmd 窗口"控制的是 curl/ffmpeg 子进程的控制台窗口。GUI 本身的控制台窗口默认隐藏，如需显示请用 `python` 而非 `pythonw` 运行脚本。

### Q: 合并后的 MP4 无法播放？

- 确认分片是明文 TS 流（不支持 AES-128 加密）
- 确认 ffmpeg 版本正常（用 `ffmpeg -version` 检查）
- 尝试用 `--no-ffmpeg` 输出 .ts 文件，很多播放器可直接播放

---

## 开源协议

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