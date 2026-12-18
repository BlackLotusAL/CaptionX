"""YouTube channel RSS watcher with live/Shorts/max-duration filtering."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass

import requests

from .config import AppConfig, ChannelConfig, FilterConfig
from .db import StateDB
from .download import probe_video_info

ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}


@dataclass
class FeedEntry:
    video_id: str
    title: str
    url: str
    published_at: str
    channel_id: str
    channel_name: str


def fetch_channel_rss(channel: ChannelConfig, timeout: int = 20) -> list[FeedEntry]:
    """Fetch latest ~15 videos from YouTube's official zero-quota RSS feed."""
    if not channel.channel_id:
        raise ValueError(f"Channel '{channel.name}' is missing channel_id in config.yaml")

    resp = requests.get(channel.rss_url, timeout=timeout)
    resp.raise_for_status()

    root = ET.fromstring(resp.text)
    entries: list[FeedEntry] = []
    for entry in root.findall("atom:entry", ATOM_NS):
        vid_el = entry.find("yt:videoId", ATOM_NS)
        title_el = entry.find("atom:title", ATOM_NS)
        pub_el = entry.find("atom:published", ATOM_NS)
        link_el = entry.find("atom:link", ATOM_NS)

        if vid_el is None or not vid_el.text:
            continue
        vid = vid_el.text.strip()
        title = (title_el.text or "").strip() if title_el is not None else ""
        published = (pub_el.text or "").strip() if pub_el is not None else ""
        url = (
            link_el.attrib.get("href", "")
            if link_el is not None
            else f"https://www.youtube.com/watch?v={vid}"
        )
        entries.append(
            FeedEntry(
                video_id=vid,
                title=title,
                url=url,
                published_at=published,
                channel_id=channel.channel_id,
                channel_name=channel.name,
            )
        )
    return entries


def classify_video(info: dict, filters: FilterConfig) -> tuple[str, int | None, bool]:
    """Apply channel filter rules to yt-dlp metadata; returns (status, duration_sec, is_live)."""
    live_status = str(info.get("live_status") or "").lower()
    is_live = bool(info.get("is_live")) or live_status in {"is_live", "is_upcoming"}
    duration = info.get("duration")
    duration_sec = int(duration) if duration is not None else None

    if filters.skip_live and is_live:
        return "skipped_live", duration_sec, True

    if duration_sec is not None:
        if duration_sec < filters.min_duration_sec:
            return "skipped_short", duration_sec, False
        if duration_sec > filters.max_duration_sec:
            return "skipped_too_long", duration_sec, False

    return "pending", duration_sec, False


def check_channels(
    cfg: AppConfig,
    db: StateDB,
    limit_per_channel: int = 15,
    dry_run: bool = False,
) -> dict[str, int]:
    """Poll all enabled channels, probe unseen videos via yt-dlp, and record in SQLite."""
    cookies_path = cfg.download.resolve_cookies_path()
    stats = {
        "rss_entries": 0,
        "already_known": 0,
        "new_pending": 0,
        "skipped_live": 0,
        "skipped_short": 0,
        "skipped_too_long": 0,
        "probe_errors": 0,
    }

    for ch in cfg.channels:
        if not ch.enabled:
            continue
        print(f"[watcher] Fetching RSS for {ch.name} ({ch.handle or ch.channel_id})...")
        entries = fetch_channel_rss(ch)[:limit_per_channel]
        stats["rss_entries"] += len(entries)

        for entry in entries:
            existing = db.get_video(entry.video_id)
            if existing is not None:
                stats["already_known"] += 1
                continue

            print(f"[watcher] Probing new video {entry.video_id}: {entry.title}")
            try:
                info = probe_video_info(
                    entry.url,
                    cookies_path=cookies_path,
                    enable_remote_ejs=cfg.download.enable_remote_ejs,
                )
            except Exception as exc:
                print(f"[watcher] WARNING: probe failed for {entry.video_id}: {exc}")
                stats["probe_errors"] += 1
                continue

            status, duration_sec, is_live = classify_video(info, cfg.filters)
            dur_label = f"{duration_sec // 60}m{duration_sec % 60:02d}s" if duration_sec is not None else "?"
            print(f"[watcher]   -> {status} (duration={dur_label}, is_live={is_live})")

            if status == "pending":
                stats["new_pending"] += 1
            elif status in stats:
                stats[status] += 1

            if not dry_run:
                db.upsert_discovered(
                    video_id=entry.video_id,
                    channel_id=entry.channel_id,
                    channel_name=entry.channel_name,
                    title=info.get("title") or entry.title,
                    url=entry.url,
                    published_at=entry.published_at,
                    duration_sec=duration_sec,
                    is_live=is_live,
                    status=status,
                )

    return stats
