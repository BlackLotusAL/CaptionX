"""SQLite task & video state store for CaptionX."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS videos (
    video_id        TEXT PRIMARY KEY,
    channel_id      TEXT NOT NULL DEFAULT '',
    channel_name    TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    chinese_title   TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL DEFAULT '',
    published_at    TEXT NOT NULL DEFAULT '',
    duration_sec    INTEGER,
    is_live         INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'pending',
    retries         INTEGER NOT NULL DEFAULT 0,
    error_message   TEXT NOT NULL DEFAULT '',
    output_dir      TEXT NOT NULL DEFAULT '',
    qa_passed       INTEGER,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);
CREATE INDEX IF NOT EXISTS idx_videos_published ON videos(published_at DESC);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class StateDB:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def get_video(self, video_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM videos WHERE video_id = ?", (video_id,)
            ).fetchone()
            return dict(row) if row else None

    def upsert_discovered(
        self,
        video_id: str,
        channel_id: str,
        channel_name: str,
        title: str,
        url: str,
        published_at: str,
        duration_sec: int | None,
        is_live: bool,
        status: str,
    ) -> bool:
        """Insert a newly discovered video; returns True if newly inserted, False if already existed."""
        existing = self.get_video(video_id)
        if existing is not None:
            return False

        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO videos (
                    video_id, channel_id, channel_name, title, url, published_at,
                    duration_sec, is_live, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    video_id,
                    channel_id,
                    channel_name,
                    title,
                    url,
                    published_at,
                    duration_sec,
                    1 if is_live else 0,
                    status,
                    now,
                    now,
                ),
            )
        return True

    def ensure_record(
        self,
        video_id: str,
        title: str = "",
        channel_id: str = "",
        channel_name: str = "",
        url: str = "",
        published_at: str = "",
        duration_sec: int | None = None,
    ) -> None:
        now = _utc_now()
        if self.get_video(video_id) is None:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO videos (
                        video_id, channel_id, channel_name, title, url, published_at,
                        duration_sec, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        video_id,
                        channel_id,
                        channel_name,
                        title,
                        url or f"https://www.youtube.com/watch?v={video_id}",
                        published_at,
                        duration_sec,
                        now,
                        now,
                    ),
                )
        else:
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE videos
                    SET title = CASE WHEN ? != '' THEN ? ELSE title END,
                        channel_id = CASE WHEN ? != '' THEN ? ELSE channel_id END,
                        channel_name = CASE WHEN ? != '' THEN ? ELSE channel_name END,
                        duration_sec = COALESCE(?, duration_sec),
                        updated_at = ?
                    WHERE video_id = ?
                    """,
                    (
                        title, title,
                        channel_id, channel_id,
                        channel_name, channel_name,
                        duration_sec,
                        now,
                        video_id,
                    ),
                )

    def mark_processing(self, video_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE videos SET status = 'processing', error_message = '', updated_at = ? WHERE video_id = ?",
                (_utc_now(), video_id),
            )

    def mark_done(
        self,
        video_id: str,
        chinese_title: str,
        output_dir: str,
        qa_passed: bool,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE videos
                SET status = 'done',
                    chinese_title = ?,
                    output_dir = ?,
                    qa_passed = ?,
                    error_message = '',
                    updated_at = ?
                WHERE video_id = ?
                """,
                (chinese_title, output_dir, 1 if qa_passed else 0, _utc_now(), video_id),
            )

    def mark_failed(self, video_id: str, error_message: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE videos
                SET status = 'failed',
                    retries = retries + 1,
                    error_message = ?,
                    updated_at = ?
                WHERE video_id = ?
                """,
                (error_message[:1000], _utc_now(), video_id),
            )

    def set_status(self, video_id: str, status: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE videos SET status = ?, updated_at = ? WHERE video_id = ?",
                (status, _utc_now(), video_id),
            )

    def get_pending_videos(self, max_retries: int = 3, limit: int = 10) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM videos
                WHERE status = 'pending' OR (status = 'failed' AND retries < ?)
                ORDER BY published_at DESC, created_at DESC
                LIMIT ?
                """,
                (max_retries, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_videos(self, limit: int = 20, status: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM videos WHERE status = ? ORDER BY published_at DESC, updated_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM videos ORDER BY published_at DESC, updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
