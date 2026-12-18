"""Environment discovery and YAML configuration loader for CaptionX."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"
LOCAL_CONFIG_PATH = PROJECT_ROOT / "config.local.yaml"
WORK_DIR = PROJECT_ROOT / "work"
OUTPUT_DIR = PROJECT_ROOT / "output"
GLOSSARY_PATH = PROJECT_ROOT / "glossary.txt"


@dataclass
class ChannelConfig:
    name: str
    handle: str = ""
    channel_id: str = ""
    enabled: bool = True

    @property
    def rss_url(self) -> str:
        return f"https://www.youtube.com/feeds/videos.xml?channel_id={self.channel_id}"


@dataclass
class FilterConfig:
    skip_live: bool = True
    min_duration_sec: int = 120
    max_duration_sec: int = 7200


@dataclass
class DownloadConfig:
    max_height: int = 1080
    prefer_premium: bool = True
    cookies_file: str = "cookies.txt"
    fetch_youtube_subtitles: bool = False
    enable_remote_ejs: bool = True

    def resolve_cookies_path(self, root: Path = PROJECT_ROOT) -> Path | None:
        if not self.cookies_file:
            return None
        p = Path(self.cookies_file)
        if not p.is_absolute():
            p = root / p
        return p if p.exists() and p.stat().st_size > 0 else None


@dataclass
class AsrConfig:
    engine: str = "whisper"
    whisper_model: str = "large-v3-turbo"
    device: str = "cuda"
    compute_type: str = "float16"
    language: str = "en"
    max_chars: int = 70
    max_duration: float = 5.2
    pause_threshold: float = 0.65


@dataclass
class TranslationConfig:
    backend: str = "agy"
    model: str | None = None
    chunk_size: int = 45
    context_window: int = 4
    timeout_sec: int = 240
    retries: int = 3


@dataclass
class SubtitleStyleConfig:
    zh_font: str = "Microsoft YaHei"
    zh_size: int = 52
    zh_color: str = "&H00FFFFFF"
    en_font: str = "Segoe UI"
    en_size: int = 32
    en_color: str = "&H00E8E8E8"
    box_color: str = "&H1A000000"
    zh_outline: int = 10
    en_outline: int = 8
    margin_lr: int = 80
    margin_v: int = 26


@dataclass
class NetflixStyleConfig:
    enabled: bool = True
    min_duration: float = 0.833
    max_duration: float = 7.0
    min_gap: float = 0.05
    chain_gap_max: float = 0.45
    max_lead_out: float = 0.70
    max_lead_in: float = 0.08
    target_zh_cps: float = 12.0
    hard_zh_cps: float = 15.0
    target_en_cps: float = 20.0
    max_zh_visual_len: float = 24.0
    max_en_chars: int = 76
    strip_trailing_zh_punc: bool = True


@dataclass
class QaConfig:
    max_missing_zh_ratio: float = 0.05
    max_zh_chars_warn: int = 30
    max_en_chars_warn: int = 80


@dataclass
class RenderConfig:
    default_mode: str = "soft"
    use_nvenc: bool = True
    cq: int = 20
    preset: str = "p5"


@dataclass
class PathsConfig:
    work_dir: Path = field(default_factory=lambda: WORK_DIR)
    output_dir: Path = field(default_factory=lambda: OUTPUT_DIR)
    db_path: Path = field(default_factory=lambda: PROJECT_ROOT / "data" / "captionx.db")
    glossary_path: Path = field(default_factory=lambda: GLOSSARY_PATH)


@dataclass
class NotifyConfig:
    enabled: bool = True
    windows_toast: bool = True
    webhook_url: str = ""


@dataclass
class ScheduleConfig:
    interval_hours: int = 6
    max_videos_per_run: int = 2
    max_retries: int = 3


@dataclass
class AppConfig:
    channels: list[ChannelConfig] = field(default_factory=list)
    filters: FilterConfig = field(default_factory=FilterConfig)
    download: DownloadConfig = field(default_factory=DownloadConfig)
    asr: AsrConfig = field(default_factory=AsrConfig)
    translation: TranslationConfig = field(default_factory=TranslationConfig)
    subtitle_style: SubtitleStyleConfig = field(default_factory=SubtitleStyleConfig)
    netflix: NetflixStyleConfig = field(default_factory=NetflixStyleConfig)
    qa: QaConfig = field(default_factory=QaConfig)
    render: RenderConfig = field(default_factory=RenderConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def _resolve_path(val: str | Path, root: Path = PROJECT_ROOT) -> Path:
    p = Path(val)
    return p if p.is_absolute() else (root / p)


def load_config(config_path: Path | None = None) -> AppConfig:
    """Load config.yaml merged with optional config.local.yaml."""
    raw: dict[str, Any] = {}
    base_file = config_path or DEFAULT_CONFIG_PATH
    if base_file.exists():
        raw = yaml.safe_load(base_file.read_text(encoding="utf-8")) or {}

    if config_path is None and LOCAL_CONFIG_PATH.exists():
        local_raw = yaml.safe_load(LOCAL_CONFIG_PATH.read_text(encoding="utf-8")) or {}
        raw = _deep_merge(raw, local_raw)

    channels = [ChannelConfig(**ch) for ch in raw.get("channels", [])]
    filters = FilterConfig(**raw.get("filters", {}))
    download = DownloadConfig(**raw.get("download", {}))
    asr = AsrConfig(**raw.get("asr", {}))
    translation = TranslationConfig(**raw.get("translation", {}))
    subtitle_style = SubtitleStyleConfig(**raw.get("subtitle_style", {}))
    netflix = NetflixStyleConfig(**raw.get("netflix", {}))
    qa = QaConfig(**raw.get("qa", {}))
    render = RenderConfig(**raw.get("render", {}))

    paths_raw = raw.get("paths", {})
    paths = PathsConfig(
        work_dir=_resolve_path(paths_raw.get("work_dir", "work")),
        output_dir=_resolve_path(paths_raw.get("output_dir", "output")),
        db_path=_resolve_path(paths_raw.get("db_path", "data/captionx.db")),
        glossary_path=_resolve_path(paths_raw.get("glossary_path", "glossary.txt")),
    )

    notify = NotifyConfig(**raw.get("notify", {}))
    schedule = ScheduleConfig(**raw.get("schedule", {}))

    return AppConfig(
        channels=channels,
        filters=filters,
        download=download,
        asr=asr,
        translation=translation,
        subtitle_style=subtitle_style,
        netflix=netflix,
        qa=qa,
        render=render,
        paths=paths,
        notify=notify,
        schedule=schedule,
    )


def find_ffmpeg_dir() -> Path | None:
    """Locate the directory containing ffmpeg.exe and ffprobe.exe."""
    found = shutil.which("ffmpeg")
    if found:
        return Path(found).resolve().parent

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        winget_pkgs = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if winget_pkgs.exists():
            for exe in winget_pkgs.glob("Gyan.FFmpeg*/**/bin/ffmpeg.exe"):
                return exe.resolve().parent

    for candidate in [Path(r"C:\ffmpeg\bin"), Path(r"C:\Program Files\ffmpeg\bin")]:
        if (candidate / "ffmpeg.exe").exists():
            return candidate
    return None


def find_ffmpeg() -> str:
    ff_dir = find_ffmpeg_dir()
    if ff_dir and (ff_dir / "ffmpeg.exe").exists():
        return str(ff_dir / "ffmpeg.exe")
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise FileNotFoundError("ffmpeg.exe not found. Please install Gyan.FFmpeg via winget.")


def find_ffprobe() -> str:
    ff_dir = find_ffmpeg_dir()
    if ff_dir and (ff_dir / "ffprobe.exe").exists():
        return str(ff_dir / "ffprobe.exe")
    found = shutil.which("ffprobe")
    if found:
        return found
    raise FileNotFoundError("ffprobe.exe not found.")


def find_agy_cli() -> str:
    """Return path to Antigravity CLI (`agy`) executable."""
    for name in ("agy.exe", "agy.cmd", "agy"):
        found = shutil.which(name)
        if found:
            return found

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        for candidate in (
            Path(local_app_data) / "agy" / "bin" / "agy.exe",
            Path(local_app_data) / "agy" / "bin" / "agy.cmd",
        ):
            if candidate.exists():
                return str(candidate)

    raise FileNotFoundError(
        "Antigravity CLI (`agy`) not found. Install via PowerShell: "
        "irm https://antigravity.google/cli/install.ps1 | iex"
    )


def find_gemini_cli() -> str:
    """Return path to gemini CLI executable (.cmd on Windows)."""
    for name in ("gemini.cmd", "gemini"):
        found = shutil.which(name)
        if found:
            return found

    app_data = os.environ.get("APPDATA")
    if app_data:
        candidate = Path(app_data) / "npm" / "gemini.cmd"
        if candidate.exists():
            return str(candidate)

    raise FileNotFoundError(
        "Gemini CLI not found. Prefer `agy` CLI for Google Ultra accounts."
    )


def ensure_cuda_dll_paths() -> None:
    """Add local CUDA Toolkit and pip nvidia DLL dirs to PATH/DLL search path on Windows."""
    extra_dirs: list[Path] = []

    cuda_root = Path(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA")
    if cuda_root.exists():
        for ver_dir in sorted(cuda_root.glob("v12*"), reverse=True):
            bin_dir = ver_dir / "bin"
            if bin_dir.exists():
                extra_dirs.append(bin_dir)

    venv_site = PROJECT_ROOT / ".venv" / "Lib" / "site-packages" / "nvidia"
    if venv_site.exists():
        for bin_dir in venv_site.glob("*/bin"):
            if bin_dir.exists():
                extra_dirs.append(bin_dir)

    current_path = os.environ.get("PATH", "")
    for d in extra_dirs:
        d_str = str(d)
        if d_str not in current_path:
            os.environ["PATH"] = d_str + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(d_str)
            except OSError:
                pass


def load_glossary(path: Path = GLOSSARY_PATH) -> str:
    """Load non-comment glossary lines."""
    if not path.exists():
        return ""
    lines = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    return "\n".join(lines)
