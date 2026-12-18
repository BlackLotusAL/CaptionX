"""CaptionX CLI entrypoint with subcommands: doctor, run, check, sync, status, render."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .config import (
    ensure_cuda_dll_paths,
    find_agy_cli,
    find_ffmpeg,
    load_config,
)
from .db import StateDB
from .pipeline import process_video, render_existing_video
from .runtime import process_lock, setup_logging
from .watcher import check_channels


def _cmd_doctor(cfg, _args: argparse.Namespace) -> None:
    print("=== CaptionX Environment Doctor ===")
    print(f"Python       : {sys.version.split()[0]} ({sys.executable})")

    try:
        ff = find_ffmpeg()
        print(f"FFmpeg       : OK ({ff})")
    except FileNotFoundError as exc:
        print(f"FFmpeg       : MISSING ({exc})")

    node = shutil.which("node") or shutil.which("deno")
    print(f"JS Runtime   : {'OK (' + node + ')' if node else 'MISSING (install Node.js or Deno for yt-dlp EJS)'}")

    try:
        ensure_cuda_dll_paths()
        import ctranslate2

        cnt = ctranslate2.get_cuda_device_count()
        print(f"CUDA (ASR)   : {'OK (' + str(cnt) + ' GPU detected)' if cnt > 0 else 'NO GPU'}")
    except Exception as exc:
        print(f"CUDA (ASR)   : ERROR ({exc})")

    cookies = cfg.download.resolve_cookies_path()
    if cookies:
        print(f"YouTube Auth : OK (cookies.txt found: {cookies}, {cookies.stat().st_size} bytes)")
    else:
        print(
            f"YouTube Auth : NOT SET ({cfg.download.cookies_file} missing; "
            "export via Way B incognito browser for 1080p60 Premium streams)"
        )

    try:
        agy = find_agy_cli()
        print(f"LLM CLI (agy): OK ({agy})")
    except FileNotFoundError:
        print(
            "LLM CLI (agy): NOT INSTALLED (for standalone/cron runs install via: "
            "irm https://antigravity.google/cli/install.ps1 | iex)"
        )

    db = StateDB(cfg.paths.db_path)
    total = len(db.list_videos(limit=1000))
    print(f"SQLite DB    : OK ({cfg.paths.db_path}, {total} tracked video(s))")
    print(f"Channels     : {len([c for c in cfg.channels if c.enabled])} enabled")
    for ch in cfg.channels:
        if ch.enabled:
            print(f"  - {ch.name} ({ch.handle}) -> {ch.rss_url}")


def _cmd_run(cfg, args: argparse.Namespace) -> None:
    db = StateDB(cfg.paths.db_path)
    process_video(
        args.video,
        cfg,
        db=db,
        asr_engine=args.asr,
        render_mode=args.mode,
        llm_backend=args.llm_backend,
        llm_model=args.llm_model,
        skip_download=args.skip_download,
        video_id_override=args.video_id,
        download_only=args.download_only,
        only_asr=args.only_asr,
        force_asr=args.force_asr,
        skip_translate=args.skip_translate,
        cpu_encode=args.cpu_encode,
    )


def _cmd_check(cfg, args: argparse.Namespace) -> None:
    db = StateDB(cfg.paths.db_path)
    stats = check_channels(
        cfg,
        db,
        limit_per_channel=args.limit,
        dry_run=args.dry_run,
    )
    print("\n[check] RSS poll summary:")
    print(json.dumps(stats, ensure_ascii=False, indent=2))


def _cmd_sync(cfg, args: argparse.Namespace) -> None:
    setup_logging()
    lock_path = cfg.paths.db_path.parent / "captionx.lock"
    with process_lock(lock_path):
        db = StateDB(cfg.paths.db_path)
        if not args.no_check:
            check_channels(cfg, db, limit_per_channel=args.rss_limit, dry_run=False)

        max_videos = args.max_videos if args.max_videos is not None else cfg.schedule.max_videos_per_run
        max_retries = args.max_retries if args.max_retries is not None else cfg.schedule.max_retries
        pending = db.get_pending_videos(max_retries=max_retries, limit=max_videos)
        if not pending:
            print("[sync] No pending videos to process.")
            return

        print(f"[sync] Processing {len(pending)} pending video(s)...")
        for item in pending:
            vid = item["video_id"]
            print(f"\n[sync] === Starting {vid}: {item['title']} ===")
            try:
                process_video(
                    item["url"] or vid,
                    cfg,
                    db=db,
                    render_mode=args.mode,
                    llm_backend=args.llm_backend,
                    llm_model=args.llm_model,
                )
            except Exception as exc:
                print(f"[sync] ERROR processing {vid}: {exc}")


def _cmd_status(cfg, args: argparse.Namespace) -> None:
    db = StateDB(cfg.paths.db_path)
    rows = db.list_videos(limit=args.limit, status=args.status)
    if not rows:
        print("No tracked videos in SQLite DB yet. Run `captionx check` or `captionx run <url>`.")
        return

    print(f"{'VIDEO_ID':<13} {'STATUS':<17} {'DUR':>7} {'PUBLISHED':<11} TITLE")
    print("-" * 100)
    for r in rows:
        dur = r.get("duration_sec")
        dur_s = f"{dur // 60}m{dur % 60:02d}s" if isinstance(dur, int) else "-"
        pub = (r.get("published_at") or "")[:10]
        title = r.get("chinese_title") or r.get("title") or ""
        if len(title) > 54:
            title = title[:51] + "..."
        print(f"{r['video_id']:<13} {r['status']:<17} {dur_s:>7} {pub:<11} {title}")


def _cmd_render(cfg, args: argparse.Namespace) -> None:
    db = StateDB(cfg.paths.db_path)
    render_existing_video(
        args.video_id,
        cfg,
        db=db,
        mode=args.mode,
        cpu_encode=args.cpu_encode,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="captionx",
        description="CaptionX: Automated bilingual subtitling pipeline for technical YouTube channels",
    )
    parser.add_argument("--config", type=Path, default=None, help="Optional custom config.yaml path")
    sub = parser.add_subparsers(dest="command", required=True)

    # doctor
    p_doc = sub.add_parser("doctor", help="Check local environment, GPU, FFmpeg, cookies, and agy CLI")
    p_doc.set_defaults(func=_cmd_doctor)

    # run
    p_run = sub.add_parser("run", help="Process a single YouTube video URL or ID")
    p_run.add_argument("video", help="YouTube URL or video ID (e.g. wrfbI5eyLAI)")
    p_run.add_argument("--asr", choices=["whisper", "youtube"], default=None)
    p_run.add_argument("--mode", choices=["soft", "hard", "both", "none"], default=None)
    p_run.add_argument("--llm-backend", choices=["agy", "gemini"], default=None)
    p_run.add_argument("--llm-model", default=None)
    p_run.add_argument("--skip-download", action="store_true")
    p_run.add_argument("--video-id", default=None)
    p_run.add_argument("--download-only", action="store_true")
    p_run.add_argument("--only-asr", action="store_true")
    p_run.add_argument("--force-asr", action="store_true")
    p_run.add_argument("--skip-translate", action="store_true")
    p_run.add_argument("--cpu-encode", action="store_true")
    p_run.set_defaults(func=_cmd_run)

    # check
    p_chk = sub.add_parser("check", help="Poll configured YouTube RSS feeds and filter/enqueue new videos")
    p_chk.add_argument("--limit", type=int, default=15, help="Max RSS entries per channel to inspect")
    p_chk.add_argument("--dry-run", action="store_true", help="Inspect and classify without writing to SQLite")
    p_chk.set_defaults(func=_cmd_check)

    # sync
    p_sync = sub.add_parser("sync", help="Poll RSS feeds and automatically process pending videos")
    p_sync.add_argument("--no-check", action="store_true", help="Skip RSS poll and process existing pending queue")
    p_sync.add_argument("--rss-limit", type=int, default=15)
    p_sync.add_argument("--max-videos", type=int, default=None, help="Max videos to process per run (default from config.yaml)")
    p_sync.add_argument("--max-retries", type=int, default=None)
    p_sync.add_argument("--mode", choices=["soft", "hard", "both", "none"], default=None)
    p_sync.add_argument("--llm-backend", choices=["agy", "gemini"], default=None)
    p_sync.add_argument("--llm-model", default=None)
    p_sync.set_defaults(func=_cmd_sync)

    # status
    p_st = sub.add_parser("status", help="Show tracked videos in SQLite DB")
    p_st.add_argument("--limit", type=int, default=20)
    p_st.add_argument("--status", default=None, help="Filter by status (pending, done, failed, skipped_*)")
    p_st.set_defaults(func=_cmd_status)

    # render
    p_ren = sub.add_parser("render", help="Render softsub MKV or Bilibili hardsub MP4 for a translated video")
    p_ren.add_argument("video_id", help="Video ID under work/<video_id>/")
    p_ren.add_argument("--mode", choices=["soft", "hard", "both"], default="hard")
    p_ren.add_argument("--cpu-encode", action="store_true")
    p_ren.set_defaults(func=_cmd_render)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    cfg = load_config(args.config)
    args.func(cfg, args)


if __name__ == "__main__":
    main()
