"""Completion and failure notifications (local JSONL log, Windows toast, optional webhook)."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import requests

from .config import NotifyConfig, PROJECT_ROOT


def _append_run_log(event: dict, logs_dir: Path | None = None) -> None:
    log_dir = logs_dir or (PROJECT_ROOT / "logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    entry = {"timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **event}
    with (log_dir / "runs.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _send_windows_toast(title: str, body: str) -> None:
    """Best-effort Windows 10/11 toast notification via PowerShell WinRT (no third-party deps)."""
    safe_title = title.replace("'", "''")[:100]
    safe_body = body.replace("'", "''")[:220]
    ps_script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$xml.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{safe_title}</text><text>{safe_body}</text></binding></visual></toast>');"
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml);"
        "$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('CaptionX');"
        "$notifier.Show($toast);"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_script],
        capture_output=True,
        check=False,
        timeout=10,
    )


def _send_webhook(url: str, title: str, text: str) -> None:
    """Send generic JSON webhook compatible with Feishu, WeCom, Discord, or custom endpoints."""
    if not url:
        return
    if "feishu" in url or "larksuite" in url:
        payload = {"msg_type": "text", "content": {"text": f"{title}\n{text}"}}
    elif "qyapi.weixin.qq.com" in url:
        payload = {"msgtype": "text", "text": {"content": f"{title}\n{text}"}}
    elif "discord.com" in url:
        payload = {"content": f"**{title}**\n{text}"}
    else:
        payload = {"title": title, "text": text}
    requests.post(url, json=payload, timeout=15).raise_for_status()


def notify_result(
    cfg: NotifyConfig,
    *,
    video_id: str,
    title: str,
    ok: bool,
    output_dir: str = "",
    summary: str = "",
    error: str = "",
) -> None:
    """Record run result in logs/runs.jsonl and dispatch configured notifications."""
    _append_run_log(
        {
            "video_id": video_id,
            "title": title,
            "status": "done" if ok else "failed",
            "output_dir": output_dir,
            "summary": summary,
            "error": error,
        }
    )

    if not cfg.enabled:
        return

    heading = f"CaptionX 完成: {title}" if ok else f"CaptionX 失败: {video_id}"
    body = f"输出目录: {output_dir}" if ok else f"错误: {error[:200]}"
    if ok and summary:
        body = f"{summary}\n{body}"

    if cfg.windows_toast:
        try:
            _send_windows_toast(heading, body)
        except Exception:
            pass

    if cfg.webhook_url:
        try:
            _send_webhook(cfg.webhook_url, heading, body)
        except Exception as exc:
            print(f"[notify] WARNING: webhook failed: {exc}")
