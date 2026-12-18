"""Generate clean video publishing Markdown (`publish.md`) from metadata, chapters, and terminology."""

from __future__ import annotations

import json
import re
from pathlib import Path

from json_repair import repair_json

from .translate import call_llm_cli


def format_timestamp(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def strip_speaker_suffix(title: str) -> str:
    """Remove trailing ` — Speaker` / `——Speaker` / ` - Speaker` suffix from a talk title."""
    cleaned = re.split(r"\s*[—–]{1,2}\s*|\s+-\s+", title.strip(), maxsplit=1)[0].strip()
    return cleaned or title.strip()


def build_publish_title(zh_title: str, channel: str = "AI Engineer") -> str:
    """Build standard publish title: `【中英双语】<主中文标题>｜<频道名>`."""
    main_title = strip_speaker_suffix(zh_title)
    ch = channel.strip() or "AI Engineer"
    return f"【中英双语】{main_title}｜{ch}"


def extract_verified_links(metadata: dict) -> dict[str, list[str] | str]:
    """Extract only real URLs from YouTube metadata (never hallucinated)."""
    desc = metadata.get("description") or ""
    raw_urls = re.findall(r"https?://[^\s<>)\]]+", desc)
    urls: list[str] = []
    seen: set[str] = set()
    for u in raw_urls:
        u = u.rstrip(".,;:!?")
        if u in seen:
            continue
        if re.search(r"ai\.engineer/(europe|worlds|summit)/\d{4}", u):
            continue
        seen.add(u)
        urls.append(u)

    talk_page = ""
    repo_links: list[str] = []
    speaker_links: list[str] = []

    for u in urls:
        if "ai.engineer/talks/" in u or "ai.engineer/code/" in u:
            if not talk_page:
                talk_page = u
        elif "github.com/" in u and len(u.rstrip("/").split("/")) >= 5:
            repo_links.append(u)
        else:
            speaker_links.append(u)

    return {
        "video_url": metadata.get("webpage_url")
        or f"https://www.youtube.com/watch?v={metadata.get('id', '')}",
        "talk_page": talk_page,
        "repo_links": repo_links,
        "speaker_links": speaker_links,
    }


def extract_chapters(metadata: dict) -> list[dict[str, str]]:
    chapters = metadata.get("chapters") or []
    result: list[dict[str, str]] = []
    for c in chapters:
        if isinstance(c, dict) and c.get("title"):
            result.append(
                {
                    "time": format_timestamp(float(c.get("start_time", 0))),
                    "en_title": str(c["title"]).strip(),
                }
            )
    return result


def generate_publish_meta_llm(
    metadata: dict,
    terminology: dict,
    cache_path: Path,
    backend: str = "agy",
    model: str | None = None,
) -> dict:
    """Use LLM CLI to generate Chinese speaker bio, intro, translated chapters, category, and tags."""
    if cache_path.exists():
        return json.loads(cache_path.read_text(encoding="utf-8"))

    title = metadata.get("title", "")
    channel = metadata.get("channel") or metadata.get("uploader") or "AI Engineer"
    desc = (metadata.get("description") or "")[:2500]
    chapters = extract_chapters(metadata)
    terms_sample = terminology.get("terms", [])[:20]

    prompt = f"""You are a senior Bilibili tech uploader & AI Engineering editor creating publishing metadata for a bilingual subtitled technical talk.
Do NOT call any tools or read/write files. Output ONLY valid JSON.

Video Title: {title}
Channel: {channel}
Chinese Title: {terminology.get("chinese_title", "")}
Summary Draft: {terminology.get("summary", "")}
Official Chapters: {json.dumps(chapters, ensure_ascii=False)}
Key Terms: {json.dumps(terms_sample, ensure_ascii=False)}
Original Description:
{desc}

Requirements:
1. `speaker_line`: Concise 1-line speaker bio in Chinese based strictly on the video metadata (do NOT start with "讲者：").
2. `intro`: 2–4 crisp, engaging Chinese sentences for the video description body (if speaker cites self-reported metrics, end with "演讲中的产出与性能数据为讲者自述。").
3. `chapters_zh`: Produce between **2 and 10** Chinese chapters (never more than 10). Always keep `00:00` first; if Official Chapters has > 10 items, consolidate adjacent minor topics into 7–10 key milestones using exact `time` strings from Official Chapters. Each chapter `title` MUST be strictly **<= 16 characters** (counting all characters including English letters, digits, spaces, and punctuation). If < 2 chapters exist, return `[]`.
4. `category`: Recommended Bilibili category (e.g. `科技 → 计算机技术`).
5. `tags`: 8–10 concise search tags (no `#` prefix).

Return ONLY valid JSON matching:
{{
  "speaker_line": "...",
  "intro": "...",
  "chapters_zh": [{{"time": "00:00", "title": "..."}}],
  "category": "科技 → 计算机技术",
  "tags": ["AI Engineer", "AI编程", "..."]
}}
"""
    raw = call_llm_cli(prompt, backend=backend, model=model, timeout_sec=180)
    parsed = json.loads(repair_json(raw))
    cache_path.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
    return parsed


def build_fallback_publish_meta(metadata: dict, terminology: dict) -> dict:
    """Deterministic fallback when running offline without cached publish_meta.json."""
    title = metadata.get("title", "")
    summary = terminology.get("summary") or ""
    chapters = [
        {"time": c["time"], "title": c["en_title"]} for c in extract_chapters(metadata)
    ]
    return {
        "speaker_line": "",
        "intro": summary or f"本期分享来自 {metadata.get('channel') or 'AI Engineer'}。",
        "chapters_zh": chapters,
        "category": "科技 → 计算机技术",
        "tags": ["AI Engineer", "AI编程", "Agent", "大模型", "双语字幕", "人工智能"],
    }


def _trim_chapter_title(title: str, max_len: int = 16) -> str:
    s = title.strip()
    if len(s) <= max_len:
        return s
    # First drop parenthetical glosses like `（Feature Maps）` or `(Dreaming)`
    s = re.sub(r"[（(][^）)]*[）)]", "", s).strip()
    s = re.sub(r"\s{2,}", " ", s)
    if len(s) <= max_len:
        return s
    return s[:max_len].rstrip(" ，、：:·—-")


def clamp_chapters(
    chapters: list[dict[str, str]],
    min_count: int = 2,
    max_count: int = 10,
    max_title_len: int = 16,
) -> list[dict[str, str]]:
    """Ensure chapter count stays in [min_count, max_count] and each title <= max_title_len chars."""
    valid = [
        {
            "time": str(c.get("time", "")).strip(),
            "title": _trim_chapter_title(str(c.get("title", "")), max_len=max_title_len),
        }
        for c in chapters
        if isinstance(c, dict) and c.get("time") and c.get("title")
    ]
    if len(valid) < min_count:
        return []
    if len(valid) <= max_count:
        return valid
    # Evenly keep max_count milestones, always preserving the first and last chapter
    n = len(valid)
    indices = [round(i * (n - 1) / (max_count - 1)) for i in range(max_count)]
    seen: set[int] = set()
    picked: list[dict[str, str]] = []
    for idx in indices:
        if idx not in seen:
            seen.add(idx)
            picked.append(valid[idx])
    return picked


def render_publish_markdown(
    publish_meta: dict,
    metadata: dict,
    out_path: Path,
    zh_title: str = "",
) -> Path:
    """Render clean, copy-paste-ready video publishing Markdown (`publish.md`)."""
    channel = metadata.get("channel") or metadata.get("uploader") or "AI Engineer"
    orig_title = metadata.get("title", "")
    links = extract_verified_links(metadata)

    display_title = build_publish_title(zh_title or orig_title, channel=channel)
    speaker_line = re.sub(
        r"^(?:讲者|演讲者)[：:]\s*", "", str(publish_meta.get("speaker_line", "")).strip()
    ).strip()
    intro = publish_meta.get("intro", "").strip()
    chapters_zh = clamp_chapters(publish_meta.get("chapters_zh") or [], min_count=2, max_count=10)
    category = publish_meta.get("category", "科技 → 计算机技术")
    tags = publish_meta.get("tags") or []

    desc_lines = [
        f"转载自 {channel} 官方视频：{links['video_url']}",
    ]
    if links["talk_page"]:
        desc_lines.append(f"官方演讲页面：{links['talk_page']}")
    for repo in links["repo_links"]:
        desc_lines.append(f"相关代码仓库：{repo}")
    if links["speaker_links"]:
        desc_lines.append(f"讲者主页：{' | '.join(links['speaker_links'])}")

    desc_lines.append(f"原标题：{strip_speaker_suffix(orig_title)}")
    if speaker_line:
        desc_lines.append(f"讲者：{speaker_line}")

    if intro:
        desc_lines.extend(["", intro])

    if chapters_zh:
        desc_lines.extend(["", "章节导航："])
        for ch in chapters_zh:
            desc_lines.append(f"{ch['time']} {ch['title']}")

    desc_lines.extend(
        [
            "",
            "自制中英双语字幕，按 Netflix 字幕规范精校时间轴与 AI 工程术语。为保证字幕阅读清晰，原画面下方讲者信息栏略有遮挡。字幕如有疏漏，欢迎指正。仅供学习交流，版权归原作者所有。",
        ]
    )
    desc_block = "\n".join(desc_lines)

    md_parts = [
        "## 一、标题",
        "",
        "```text",
        display_title,
        "```",
        "",
        "## 二、简介",
        "",
        "```text",
        desc_block,
        "```",
        "",
        "## 三、分区与标签",
        "",
        f"- **推荐分区**：{category}",
        f"- **标签**：`{', '.join(tags)}`",
        "",
    ]

    out_path.write_text("\n".join(md_parts), encoding="utf-8")
    return out_path
