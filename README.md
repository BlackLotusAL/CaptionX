# CaptionX

面向技术类 YouTube 频道（默认配置 **[AI Engineer](https://www.youtube.com/@aiDotEngineer)**）的自动化中英双语字幕制作与追更流水线。

## 核心特性

- **保留原声与原版音轨**：不做 AI 配音，下载时显式锁定 YouTube 原版英文音轨，避免误选多语种自动配音轨。
- **YouTube Premium 高码率优先**：支持通过 `cookies.txt` 鉴权，优先拉取 1080p60 Premium / 高码率视频流。
- **本地 GPU 语音转写**：基于 `faster-whisper`（`large-v3-turbo`）提取词级时间戳，并内置去孤儿词与碎片合并断句。
- **领域术语校对与双语翻译**：结合视频元数据（标题、简介、章节）与 [glossary.txt](glossary.txt) 分块校对翻译，支持断点续传。
- **Netflix 规范字幕后处理**：自动去除行尾中文句号/逗号、合并短闪句、桥接短空隙、控制阅读速度（CPS）并强制保留相邻字幕安全间隔。
- **灵活输出与发片物料**：默认输出无损软封装 `.mkv`（内嵌双语 `.ass` 与封面），支持一键硬件加速压制硬字幕 `.mp4`；自动生成 `16:9` / `4:3` 双比例封面与 `publish.md` 发布文案。
- **自动化追更调度**：通过 YouTube 官方 RSS 巡检新片，使用 SQLite 管理任务状态，支持直播/Shorts/超长录像过滤、并发锁、轮转日志与桌面/Webhook 通知。

---

## 环境要求

- Python 3.10–3.12（含项目虚拟环境 `.venv`）
- FFmpeg（含 `libass`，支持 `h264_nvenc` / `h264_mf` / `libx264` 自动降级）
- Node.js 或 Deno（用于 `yt-dlp` YouTube JS 挑战求解）
- NVIDIA GPU + CUDA（用于本地 `faster-whisper` 加速）
- [Antigravity CLI (`agy`)](https://antigravity.google)（用于无头调用大模型执行校对、翻译与文案生成）

---

## 配置与使用

### 1. 安装与环境自检

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -e .
.\.venv\Scripts\captionx.exe doctor
```

安装并登录 `agy` CLI：

```powershell
irm https://antigravity.google/cli/install.ps1 | iex
agy
```

### 2. 配置 YouTube Cookies（可选，用于解锁 Premium 流与降低限流）

1. 在浏览器无痕/隐私窗口中登录 YouTube 账号。
2. 使用扩展（如 **Get cookies.txt LOCALLY**）导出 `youtube.com` 的 Netscape 格式文件，保存为项目根目录下的 `cookies.txt`（已由 `.gitignore` 忽略）。
3. 直接关闭无痕窗口（不要点击退出登录）。

### 3. 常用命令

```powershell
# 巡检配置频道的 RSS 新片，按 config.yaml 规则过滤并入库
.\.venv\Scripts\captionx.exe check

# 查看 SQLite 中跟踪的视频与任务状态
.\.venv\Scripts\captionx.exe status

# 处理单条视频（默认输出无损软封装 MKV、双比例封面与 publish.md）
.\.venv\Scripts\captionx.exe run <youtube_url_or_id>

# 为已翻译完成的视频压制硬字幕 MP4
.\.venv\Scripts\captionx.exe render <video_id> --mode hard

# 巡检 RSS 并自动处理待办队列中的新片
.\.venv\Scripts\captionx.exe sync --max-videos 2 --mode soft
```

### 4. Windows 定时巡检

```powershell
# 注册定时任务（默认每 6 小时执行一次）
.\scripts\install_schedule.ps1 -IntervalHours 6 -MaxVideos 2 -Mode soft

# 查看、手动触发或移除定时任务
Get-ScheduledTask -TaskName "CaptionX-AutoSync"
Start-ScheduledTask -TaskName "CaptionX-AutoSync"
.\scripts\uninstall_schedule.ps1
```

### 5. 输出目录结构

每个已处理视频归档于 `output/<日期> <中文标题>/`：

```text
output/<日期> <中文标题>/
├── <中文标题>.mkv               # 无损软封装（内嵌默认双语 .ass 与封面）
├── <中文标题> [硬字幕].mp4      # 可选，执行 render --mode hard 后生成
├── cover_16x9.jpg               # 1280×720 横屏封面
├── cover_4x3.jpg                # 1280×960 4:3 封面
├── publish.md                   # 标题、简介、章节导航、分区与标签
├── summary.json                 # 原始 video_id、链接、摘要与 QA 报表
└── subtitles/
    ├── <中文标题>.ass
    └── <中文标题>.srt
```

---

## 配置与日志

- **主配置**：[config.yaml](config.yaml)（频道列表、时长过滤、下载选流、ASR、Netflix 字幕参数、样式、QA 阈值与通知开关）；本机私有覆盖可写入 `config.local.yaml`。
- **术语表**：[glossary.txt](glossary.txt)
- **日志与状态**：`data/captionx.db`、`logs/captionx.log`、`logs/scheduler.log`、`logs/runs.jsonl`
