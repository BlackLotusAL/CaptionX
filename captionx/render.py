"""FFmpeg rendering: lossless soft-mux MKV and NVENC hardware-accelerated hardsub MP4."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

from .config import find_ffmpeg


def mux_softsub_mkv(
    video_path: Path,
    ass_path: Path,
    output_mkv: Path,
    cover_path: Path | None = None,
) -> float:
    """Losslessly mux video + ASS bilingual subtitle (and optional cover art) into MKV."""
    ffmpeg = find_ffmpeg()
    output_mkv.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(video_path.resolve()),
        "-i",
        str(ass_path.resolve()),
        "-map",
        "0:v",
        "-map",
        "0:a",
        "-map",
        "1:0",
        "-c:v",
        "copy",
        "-c:a",
        "copy",
        "-c:s",
        "ass",
        "-metadata:s:s:0",
        "language=chi",
        "-metadata:s:s:0",
        "title=中英双语 (CaptionX)",
        "-disposition:s:0",
        "default",
    ]
    if cover_path and cover_path.exists() and cover_path.stat().st_size > 0:
        cmd.extend(
            [
                "-attach",
                str(cover_path.resolve()),
                "-metadata:s:t:0",
                "mimetype=image/jpeg",
                "-metadata:s:t:0",
                "filename=cover.jpg",
            ]
        )
    cmd.append(str(output_mkv.resolve()))

    t0 = time.time()
    print(f"[render] Soft-muxing MKV -> {output_mkv}")
    subprocess.run(cmd, check=True)
    elapsed = time.time() - t0
    print(f"[render] Soft-mux completed in {elapsed:.1f}s")
    return elapsed


def _build_hardsub_cmd(
    ffmpeg: str,
    video_path: Path,
    ass_rel: str,
    output_mp4: Path,
    encoder: str,
    cq: int,
    preset: str,
) -> list[str]:
    vf = f"ass='{ass_rel}'"
    cmd = [ffmpeg, "-y", "-i", str(video_path.resolve()), "-vf", vf]
    if encoder == "h264_nvenc":
        cmd.extend(
            [
                "-c:v", "h264_nvenc",
                "-preset", preset,
                "-rc", "vbr",
                "-cq", str(cq),
                "-b:v", "0",
                "-pix_fmt", "yuv420p",
            ]
        )
    elif encoder == "h264_mf":
        cmd.extend(
            [
                "-c:v", "h264_mf",
                "-rate_control", "quality",
                "-quality", "80",
                "-pix_fmt", "yuv420p",
            ]
        )
    else:
        cmd.extend(
            [
                "-c:v", "libx264",
                "-preset", "fast",
                "-crf", str(cq),
                "-pix_fmt", "yuv420p",
            ]
        )
    cmd.extend(["-c:a", "copy", "-movflags", "+faststart", str(output_mp4.resolve())])
    return cmd


def burn_hardsub_mp4(
    video_path: Path,
    ass_path: Path,
    output_mp4: Path,
    use_nvenc: bool = True,
    cq: int = 20,
    preset: str = "p5",
) -> tuple[float, str]:
    """Burn ASS subtitles into MP4 with automatic encoder fallback (nvenc -> mf -> libx264)."""
    ffmpeg = find_ffmpeg()
    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    # Copy to a temporary ASCII-safe filename in the same directory so commas/quotes/CJK in the
    # human-readable .ass filename never break FFmpeg's filtergraph parser on Windows.
    cwd_path = ass_path.resolve().parent
    tmp_ass = cwd_path / "_captionx_burn_tmp.ass"
    shutil.copy2(ass_path, tmp_ass)

    encoders = ["h264_nvenc", "h264_mf", "libx264"] if use_nvenc else ["libx264"]
    last_err: Exception | None = None

    try:
        for enc in encoders:
            cmd = _build_hardsub_cmd(ffmpeg, video_path, tmp_ass.name, output_mp4, enc, cq, preset)
            t0 = time.time()
            print(f"[render] Hardsubbing MP4 ({enc}) -> {output_mp4}")
            proc = subprocess.run(
                cmd, cwd=str(cwd_path), capture_output=True, text=True, encoding="utf-8", errors="replace"
            )
            if proc.returncode == 0:
                elapsed = time.time() - t0
                print(f"[render] Hardsub ({enc}) completed in {elapsed:.1f}s")
                return elapsed, enc
            err_tail = "\n".join((proc.stderr or "").splitlines()[-8:])
            print(f"[render] Encoder {enc} failed, trying fallback...\n{err_tail}")
            last_err = RuntimeError(f"FFmpeg {enc} failed: {err_tail}")
    finally:
        tmp_ass.unlink(missing_ok=True)

    raise last_err or RuntimeError("All hardsub encoders failed")
