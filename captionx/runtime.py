"""Rotating logging and single-instance lockfile utilities for unattended runs."""

from __future__ import annotations

import logging
import os
import sys
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterator

from .config import PROJECT_ROOT


def setup_logging(logs_dir: Path | None = None, level: int = logging.INFO) -> Path:
    """Configure console + rotating file logger (5 MB x 5 backups)."""
    log_dir = logs_dir or (PROJECT_ROOT / "logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "captionx.log"

    root = logging.getLogger("captionx")
    root.setLevel(level)
    if not root.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
        fh = RotatingFileHandler(
            str(log_file), maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        root.addHandler(fh)

        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    return log_file


def _pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


@contextmanager
def process_lock(lock_path: Path) -> Iterator[None]:
    """Prevent overlapping scheduled `captionx sync` runs via a PID lockfile."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.exists():
        raw = lock_path.read_text(encoding="utf-8", errors="ignore").strip()
        if raw.isdigit() and _pid_is_running(int(raw)):
            raise RuntimeError(
                f"Another CaptionX sync process (PID {raw}) is already running ({lock_path})."
            )
        lock_path.unlink(missing_ok=True)

    lock_path.write_text(str(os.getpid()), encoding="utf-8")
    try:
        yield
    finally:
        lock_path.unlink(missing_ok=True)
