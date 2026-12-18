"""Download YouTube video (with 1080p60 Premium bitrate preference & cookies.txt) and metadata."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from .config import DownloadConfig, WORK_DIR, find_ffmpeg_dir


def normalize_video_url(video_or_url: str) -> str:
    if video_or_url.startswith(("http://", "https://")):
        return video_or_url
    return f"https://www.youtube.com/watch?v={video_or_url}"


def _base_ytdlp_args(
    cookies_path: Path | None = None,
    enable_remote_ejs: bool = True,
) -> list[str]:
    args: list[str] = [sys.executable, "-m", "yt_dlp", "--no-playlist"]
    if shutil.which("deno"):
        args.extend(["--js-runtimes", "deno"])
    elif shutil.which("node"):
        args.extend(["--js-runtimes", "node"])
    if enable_remote_ejs:
        args.extend(["--remote-components", "ejs:github"])
    if cookies_path and cookies_path.exists() and cookies_path.stat().st_size > 0:
        args.extend(["--cookies", str(cookies_path)])
    return args


def probe_video_info(
    video_or_url: str,
    cookies_path: Path | None = None,
    enable_remote_ejs: bool = True,
) -> dict:
    """Fetch full yt-dlp JSON metadata without downloading media (for RSS filtering)."""
    url = normalize_video_url(video_or_url)
    cmd = _base_ytdlp_args(cookies_path=cookies_path, enable_remote_ejs=enable_remote_ejs)
    cmd.extend(["--dump-json", "--skip-download", url])
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    # yt-dlp may output warnings before JSON; take the last JSON line
    for line in reversed(res.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    raise ValueError(f"Could not parse yt-dlp JSON output for {url}")


def download_video(
    video_or_url: str,
    dl_cfg: DownloadConfig | None = None,
    work_dir: Path = WORK_DIR,
    cookies_path: Path | None = None,
) -> Path:
    """Download video (preferring 1080p60 Premium high-bitrate streams), .info.json, and optional captions."""
    cfg = dl_cfg or DownloadConfig()
    url = normalize_video_url(video_or_url)
    ff_dir = find_ffmpeg_dir()
    resolved_cookies = cookies_path if cookies_path is not None else cfg.resolve_cookies_path()

    if resolved_cookies:
        print(f"[download] Using YouTube cookies: {resolved_cookies}")
    else:
        print(
            "[download] No cookies.txt found; proceeding unauthenticated "
            "(export cookies.txt via Way B to guarantee YouTube Premium streams)."
        )

    base_args = _base_ytdlp_args(
        cookies_path=resolved_cookies,
        enable_remote_ejs=cfg.enable_remote_ejs,
    )

    id_cmd = [*base_args, "--print", "id", url]
    res = subprocess.run(id_cmd, capture_output=True, text=True, check=True)
    video_id = res.stdout.strip().splitlines()[-1].strip()

    job_dir = work_dir / video_id
    job_dir.mkdir(parents=True, exist_ok=True)
    out_tpl = str(job_dir / "source.%(ext)s")

    h = cfg.max_height
    # Always prioritize original English audio track so YouTube AI auto-dubbed tracks (e.g. Ukrainian 140-12)
    # can NEVER win over the original English track due to a 0.003 kbps bitrate tie-breaker.
    audio_sel = (
        "bestaudio[ext=m4a][format_note*=original]/"
        "bestaudio[ext=m4a][language^=en]/"
        "bestaudio[format_note*=original]/"
        "bestaudio[language^=en]/"
        "bestaudio[ext=m4a]/"
        "bestaudio"
    )
    if cfg.prefer_premium:
        # Prefer explicit YouTube Premium enhanced-bitrate streams (e.g. 721/356/616) first,
        # falling back to highest-bitrate 1080p60 stream if a video has no Premium format.
        # Put `lang` first in -S so original audio language always outranks dubbed tracks.
        fmt = (
            f"bestvideo[height<={h}][format_note*=Premium]+({audio_sel})/"
            f"bestvideo[height<={h}]+({audio_sel})/"
            f"best[height<={h}]/best"
        )
        sort_args = ["-S", f"lang,res:{h},fps,tbr"]
    else:
        fmt = (
            f"bestvideo[height<={h}][ext=mp4]+({audio_sel})/"
            f"bestvideo[height<={h}]+({audio_sel})/"
            f"best[height<={h}]/best"
        )
        sort_args = ["-S", "lang"]

    cmd = [
        *base_args,
        "-f",
        fmt,
        *sort_args,
        "--merge-output-format",
        "mp4",
        "--write-info-json",
        "--write-thumbnail",
        "--convert-thumbnails",
        "jpg",
        "-o",
        out_tpl,
    ]
    if ff_dir:
        cmd.extend(["--ffmpeg-location", str(ff_dir)])
    cmd.append(url)

    mode_label = f"{h}p Premium-preferred" if cfg.prefer_premium else f"{h}p standard"
    print(f"[download] Downloading {mode_label} video + metadata for {video_id} -> {job_dir}")
    subprocess.run(cmd, check=True)

    if cfg.fetch_youtube_subtitles:
        sub_cmd = [
            *base_args,
            "--skip-download",
            "--write-sub",
            "--write-auto-sub",
            "--sub-lang",
            "en",
            "--sub-format",
            "json3/vtt/srt/best",
            "-o",
            out_tpl,
            url,
        ]
        print("[download] Attempting best-effort YouTube EN caption download...")
        sub_res = subprocess.run(sub_cmd, check=False)
        if sub_res.returncode != 0:
            print(
                "[download] WARNING: YouTube caption download failed (likely HTTP 429); "
                "using local faster-whisper instead."
            )

    return job_dir


def load_video_metadata(job_dir: Path) -> dict:
    """Load yt-dlp .info.json metadata for a downloaded job."""
    info_files = list(job_dir.glob("*.info.json"))
    if not info_files:
        return {}
    return json.loads(info_files[0].read_text(encoding="utf-8"))


def find_or_fetch_thumbnail(job_dir: Path, metadata: dict | None = None) -> Path | None:
    """Return local cover JPG under job_dir (converting/downloading from metadata if missing)."""
    jpg_path = job_dir / "source.jpg"
    if jpg_path.exists() and jpg_path.stat().st_size > 0:
        return jpg_path

    # Convert any existing webp/png thumbnail downloaded by yt-dlp
    for ext in (".jpeg", ".png", ".webp"):
        cand = job_dir / f"source{ext}"
        if cand.exists() and cand.stat().st_size > 0:
            try:
                from PIL import Image

                with Image.open(cand) as img:
                    img.convert("RGB").save(jpg_path, "JPEG", quality=95)
                return jpg_path
            except Exception:
                return cand

    # Fallback: fetch thumbnail URL from metadata or YouTube i.ytimg.com
    meta = metadata or load_video_metadata(job_dir)
    video_id = meta.get("id") or job_dir.name
    urls: list[str] = []
    if meta.get("thumbnail"):
        urls.append(str(meta["thumbnail"]))
    urls.extend(
        [
            f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
            f"https://i.ytimg.com/vi/{video_id}/sddefault.jpg",
            f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        ]
    )

    try:
        from io import BytesIO
        import requests
        from PIL import Image

        for url in urls:
            try:
                resp = requests.get(url, timeout=15)
                if resp.status_code == 200 and len(resp.content) > 2048:
                    with Image.open(BytesIO(resp.content)) as img:
                        img.convert("RGB").save(jpg_path, "JPEG", quality=95)
                    print(f"[download] Saved cover thumbnail -> {jpg_path}")
                    return jpg_path
            except Exception:
                continue
    except Exception:
        pass
    return None


def generate_cover_variants(src_thumb: Path, out_dir: Path) -> tuple[Path, Path]:
    """Generate exact 16:9 (`cover_16x9.jpg`, 1280x720) and 4:3 (`cover_4x3.jpg`, 1280x960) covers.

    Uses a darkened, blurred ambient canvas with a subtle top/bottom feather for 4:3 so
    logos, headlines, and edge-aligned speaker faces are never chopped off.
    """
    from PIL import Image, ImageEnhance, ImageFilter

    out_dir.mkdir(parents=True, exist_ok=True)
    cover_16x9 = out_dir / "cover_16x9.jpg"
    cover_4x3 = out_dir / "cover_4x3.jpg"

    with Image.open(src_thumb) as raw:
        img = raw.convert("RGB")
        w, h = img.size

        # 1. Exact 16:9 (1280x720) via center crop if aspect differs, else high-quality resize
        target_w16, target_h16 = 1280, 720
        cur_ratio = w / h
        target_ratio = target_w16 / target_h16
        if abs(cur_ratio - target_ratio) > 0.01:
            if cur_ratio > target_ratio:
                new_w = int(round(h * target_ratio))
                left = (w - new_w) // 2
                img_16 = img.crop((left, 0, left + new_w, h))
            else:
                new_h = int(round(w / target_ratio))
                top = (h - new_h) // 2
                img_16 = img.crop((0, top, w, top + new_h))
        else:
            img_16 = img
        if img_16.size != (target_w16, target_h16):
            img_16 = img_16.resize((target_w16, target_h16), Image.Resampling.LANCZOS)
        img_16.save(cover_16x9, "JPEG", quality=95)

        # 2. Exact 4:3 (1280x960): blurred ambient background + full 16:9 artwork feathered in center
        target_w4, target_h4 = 1280, 960
        # Stretch-cover and heavy blur + darken for seamless ambient backdrop
        bg_scale = max(target_w4 / target_w16, target_h4 / target_h16)
        bg_w = int(round(target_w16 * bg_scale))
        bg_h = int(round(target_h16 * bg_scale))
        bg = img_16.resize((bg_w, bg_h), Image.Resampling.LANCZOS)
        bx = (bg_w - target_w4) // 2
        by = (bg_h - target_h4) // 2
        bg = bg.crop((bx, by, bx + target_w4, by + target_h4))
        bg = bg.filter(ImageFilter.GaussianBlur(radius=42))
        bg = ImageEnhance.Brightness(bg).enhance(0.42)

        # Build soft vertical feather mask (28px smooth transition at top & bottom of the 16:9 artwork)
        feather = 28
        mask = Image.new("L", (target_w16, target_h16), 255)
        pixels = mask.load()
        for y in range(feather):
            alpha = int(round(255 * (y + 1) / (feather + 1)))
            for x in range(target_w16):
                pixels[x, y] = alpha
                pixels[x, target_h16 - 1 - y] = alpha

        y_offset = (target_h4 - target_h16) // 2
        bg.paste(img_16, (0, y_offset), mask)
        bg.save(cover_4x3, "JPEG", quality=95)

    return cover_16x9, cover_4x3
