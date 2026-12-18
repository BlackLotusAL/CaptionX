"""Netflix Timed Text Style Guide post-processor for bilingual Chinese/English subtitles.

Implements:
1. Simplified Chinese typography normalization (no trailing 。/，, space-separated internal sentences,
   Chinese quotes, CJK-Latin spacing).
2. Smart micro-cue & orphan-tail merging to eliminate jarring < 0.833s flashes.
3. Netflix timing optimization: gap chaining (eliminates 50-450ms flash-blinks), reading-speed
   lead-out extension (lowers CPS), minimum display duration floor (0.833s), and strict >= 50ms gap.
4. Comprehensive Netflix compliance QA metrics.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .asr import Cue


@dataclass
class NetflixConfig:
    enabled: bool = True
    min_duration: float = 0.833      # Netflix 5/6s floor
    max_duration: float = 7.0        # Netflix 7s cap
    min_gap: float = 0.05            # 50ms (3 frames @60fps)
    chain_gap_max: float = 0.45      # Snap flash gaps (50-450ms) to eliminate blink
    max_lead_out: float = 0.70       # Extend fast/short cues into trailing silence
    max_lead_in: float = 0.08        # Tiny lead-in for ultra-short cues
    target_zh_cps: float = 12.0      # Netflix ZH reading speed target
    hard_zh_cps: float = 15.0        # Hard warning threshold
    target_en_cps: float = 20.0      # Netflix EN reading speed target
    max_zh_visual_len: float = 24.0  # Visual CJK-equivalent width cap for single-line ZH
    max_en_chars: int = 76           # Safe single-line cap for bottom EN track
    strip_trailing_zh_punc: bool = True


def visual_zh_len(text: str) -> float:
    """Estimate CJK-equivalent width (CJK char = 1.0, ASCII/Latin = 0.55)."""
    return sum(1.0 if ord(ch) > 127 else 0.55 for ch in text.strip())


def _replace_ascii_quotes_zh(text: str) -> str:
    """Convert straight ASCII double quotes inside Chinese text to paired Chinese quotes “...”."""
    if '"' not in text:
        return text
    out: list[str] = []
    open_q = True
    for ch in text:
        if ch == '"':
            out.append("“" if open_q else "”")
            open_q = not open_q
        else:
            out.append(ch)
    return "".join(out)


def normalize_zh_netflix(text: str, strip_trailing_punc: bool = True) -> str:
    """Apply Netflix Simplified Chinese typography & punctuation conventions."""
    s = text.strip()
    if not s:
        return ""

    # Normalize ellipsis & quotes
    s = re.sub(r"\.{3,}", "……", s)
    s = _replace_ascii_quotes_zh(s)

    # Normalize CJK <-> ASCII alphanumeric spacing (盘古之白)
    s = re.sub(r"([\u4e00-\u9fff])([A-Za-z0-9])", r"\1 \2", s)
    s = re.sub(r"([A-Za-z0-9])([\u4e00-\u9fff])", r"\1 \2", s)

    # Remove spaces directly adjacent to full-width Chinese punctuation
    s = re.sub(r"\s+([，。？！、：；》」』）])", r"\1", s)
    s = re.sub(r"([《「『（])\s+", r"\1", s)

    # Convert internal Chinese period `。` (followed by more text) into a clean single space
    # unless immediately inside closing quotes
    s = re.sub(r"。\s*(?=[^\s”」』）》])", " ", s)

    # Strip trailing period/comma per Netflix Simplified Chinese style guide
    # Keep ？ ！ …… —— and keep `.` if part of an English extension/version like Node.js
    if strip_trailing_punc:
        s = re.sub(r"[。，,;；]+$", "", s)
        # Strip trailing ASCII period only if preceded by CJK or space (not e.g. "Node.js" or "Mr.")
        s = re.sub(r"(?<=[\u4e00-\u9fff])\.$", "", s)
        # Also strip `。` right before a closing quote at end of line if no other punct
        s = re.sub(r"。”$", "”", s)

    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def normalize_en_netflix(text: str) -> str:
    s = re.sub(r"\s+", " ", text.strip())
    return s


def _join_zh_cues(zh_a: str, zh_b: str, en_a: str) -> str:
    a = zh_a.strip()
    b = zh_b.strip()
    if not a:
        return b
    if not b:
        return a
    if a.endswith(("？", "！", "……", "——", "：", "，", "、")):
        return f"{a} {b}" if a.endswith(("？", "！")) else f"{a}{b}"
    # If English clause ended with sentence terminator, separate Chinese clauses with a space (Netflix style)
    if en_a.strip().endswith((".", "?", "!")):
        return f"{a} {b}"
    # If English clause ended with comma/semicolon, add Chinese comma for clarity
    if en_a.strip().endswith((",", ";", ":")):
        return f"{a}，{b}"
    # Mid-sentence continuation: connect directly (avoiding double space when ASCII touches CJK)
    if (ord(a[-1]) <= 127) != (ord(b[0]) <= 127):
        return f"{a} {b}"
    if ord(a[-1]) <= 127 and ord(b[0]) <= 127:
        return f"{a} {b}"
    return f"{a}{b}"


def _can_merge(a: Cue, b: Cue, cfg: NetflixConfig, max_gap: float = 0.55) -> bool:
    gap = b.start - a.end
    if gap > max_gap or gap < -0.5:
        return False
    combined_dur = b.end - a.start
    if combined_dur > min(6.5, cfg.max_duration):
        return False
    combined_en = f"{a.en.strip()} {b.en.strip()}".strip()
    if len(combined_en) > cfg.max_en_chars:
        return False
    combined_zh = normalize_zh_netflix(_join_zh_cues(a.zh, b.zh, a.en), cfg.strip_trailing_zh_punc)
    if visual_zh_len(combined_zh) > cfg.max_zh_visual_len + 1.5:
        return False
    return True


def _do_merge(a: Cue, b: Cue, cfg: NetflixConfig) -> Cue:
    en = normalize_en_netflix(f"{a.en.strip()} {b.en.strip()}")
    zh = normalize_zh_netflix(_join_zh_cues(a.zh, b.zh, a.en), cfg.strip_trailing_zh_punc)
    return Cue(id=a.id, start=a.start, end=max(a.end, b.end), en=en, zh=zh)


def merge_micro_and_orphan_cues(cues: list[Cue], cfg: NetflixConfig) -> tuple[list[Cue], int]:
    """Merge ultra-short cues (< 0.833s) and orphan tails with their natural neighbor."""
    items = [Cue(id=c.id, start=c.start, end=c.end, en=c.en, zh=c.zh) for c in cues]
    merged_count = 0

    changed = True
    while changed:
        changed = False
        i = 0
        while i < len(items):
            cur = items[i]
            dur = cur.end - cur.start
            zh_v = visual_zh_len(cur.zh)
            en_l = len(cur.en.strip())
            zh_cps = zh_v / max(0.1, dur)

            is_micro = dur < cfg.min_duration
            is_orphan_tail = en_l <= 18 and dur < 1.2
            is_tiny_filler = zh_v <= 4.0 and dur < 1.1
            is_too_fast = zh_cps > cfg.hard_zh_cps and dur < 1.3

            if not (is_micro or is_orphan_tail or is_tiny_filler or is_too_fast):
                i += 1
                continue

            can_prev = i > 0 and _can_merge(items[i - 1], cur, cfg)
            can_next = (i + 1 < len(items)) and _can_merge(cur, items[i + 1], cfg)

            if not can_prev and not can_next:
                i += 1
                continue

            # Pick the linguistically more natural merge direction
            merge_prev = False
            if can_prev and can_next:
                prev_ends_sent = items[i - 1].en.strip().endswith((".", "?", "!"))
                cur_ends_sent = cur.en.strip().endswith((".", "?", "!"))
                gap_prev = cur.start - items[i - 1].end
                gap_next = items[i + 1].start - cur.end

                if not prev_ends_sent and cur_ends_sent:
                    merge_prev = True
                elif prev_ends_sent and not cur_ends_sent:
                    merge_prev = False
                else:
                    merge_prev = gap_prev <= gap_next
            elif can_prev:
                merge_prev = True

            if merge_prev:
                items[i - 1] = _do_merge(items[i - 1], cur, cfg)
                del items[i]
            else:
                items[i] = _do_merge(cur, items[i + 1], cfg)
                del items[i + 1]

            merged_count += 1
            changed = True
            # Stay at same index to check further cascading if needed
            if merge_prev:
                i = max(0, i - 1)

    return items, merged_count


def optimize_timings_netflix(cues: list[Cue], cfg: NetflixConfig) -> tuple[list[Cue], dict]:
    """Apply Netflix gap-chaining, lead-out/lead-in extension, and strict min_gap enforcement."""
    items = [Cue(id=i + 1, start=max(0.0, float(c.start)), end=max(0.0, float(c.end)), en=c.en, zh=c.zh) for i, c in enumerate(cues)]
    chained = 0
    extended = 0
    overlaps_fixed = 0

    n = len(items)
    for i in range(n):
        c = items[i]
        if c.end <= c.start:
            c.end = round(c.start + cfg.min_duration, 3)

        dur = c.end - c.start
        zh_v = visual_zh_len(c.zh)
        en_l = len(c.en.strip())
        next_start = items[i + 1].start if i + 1 < n else None

        # Desired end time for comfortable reading speed & minimum duration floor
        needed_for_floor = cfg.min_duration
        needed_for_zh = zh_v / cfg.target_zh_cps
        needed_for_en = en_l / cfg.target_en_cps
        desired_dur = min(cfg.max_duration, max(dur, needed_for_floor, needed_for_zh, min(needed_for_en, dur + cfg.max_lead_out)))

        if next_start is not None:
            gap = next_start - c.end
            max_allowed_end = min(c.start + cfg.max_duration, next_start - cfg.min_gap)

            # 1. Close distracting flash gaps (50ms..450ms) by chaining cleanly to next_start - min_gap
            if cfg.min_gap < gap <= cfg.chain_gap_max and max_allowed_end > c.end:
                c.end = round(max_allowed_end, 3)
                chained += 1
            # 2. Otherwise extend short/fast cues gently into trailing silence (up to max_lead_out)
            elif desired_dur > dur and max_allowed_end > c.end:
                target_end = min(c.start + desired_dur, c.end + cfg.max_lead_out, max_allowed_end)
                if target_end > c.end + 0.01:
                    c.end = round(target_end, 3)
                    extended += 1
        else:
            # Final cue in video: allow lead-out up to max_lead_out
            if desired_dur > dur:
                target_end = min(c.start + desired_dur, c.end + cfg.max_lead_out, c.start + cfg.max_duration)
                if target_end > c.end + 0.01:
                    c.end = round(target_end, 3)
                    extended += 1

        # 3. Tiny lead-in (up to 80ms) if still under min_duration and preceded by silence
        if (c.end - c.start) < cfg.min_duration:
            prev_end = items[i - 1].end if i > 0 else 0.0
            avail_lead_in = max(0.0, c.start - (prev_end + cfg.min_gap))
            shift = min(cfg.max_lead_in, avail_lead_in, cfg.min_duration - (c.end - c.start))
            if shift > 0.01:
                c.start = round(c.start - shift, 3)
                extended += 1

    # 4. Strict final monotonicity, max_duration cap, & min_gap pass (guarantees 0 overlaps, 0 touches, <= max_duration)
    for i in range(n):
        c = items[i]
        c.start = round(max(0.0, c.start), 3)
        c.end = round(max(c.start + 0.2, c.end), 3)
        # Clamp abnormally long Whisper pause-stretched cues to Netflix max_duration (7.0s)
        max_cap = 4.0 if len(c.en.strip()) <= 16 and (c.end - c.start) > cfg.max_duration else cfg.max_duration
        if c.end - c.start > max_cap:
            c.end = round(c.start + max_cap, 3)
        if i > 0 and c.start < items[i - 1].end + cfg.min_gap:
            clamped = round(c.start - cfg.min_gap, 3)
            if clamped > items[i - 1].start + 0.05:
                items[i - 1].end = clamped
            else:
                items[i - 1].end = max(items[i - 1].start + 0.02, round(c.start - 0.02, 3))
                if items[i - 1].end >= c.start:
                    c.start = round(items[i - 1].end + 0.02, 3)
                    c.end = max(c.end, round(c.start + 0.2, 3))
            overlaps_fixed += 1
        c.id = i + 1

    return items, {
        "gaps_chained": chained,
        "cues_extended": extended,
        "overlaps_fixed": overlaps_fixed,
    }


def apply_netflix_postprocess(cues: list[Cue], cfg: NetflixConfig | None = None) -> tuple[list[Cue], dict]:
    """Run full Netflix optimization pipeline: typography -> micro-cue merge -> timing optimization."""
    ncfg = cfg or NetflixConfig()
    # Step 1: Typography normalization
    normed = [
        Cue(
            id=c.id,
            start=c.start,
            end=c.end,
            en=normalize_en_netflix(c.en),
            zh=normalize_zh_netflix(c.zh, strip_trailing_punc=ncfg.strip_trailing_zh_punc),
        )
        for c in cues
    ]
    if not ncfg.enabled:
        return normed, {"merged_cues": 0, "gaps_chained": 0, "cues_extended": 0, "overlaps_fixed": 0}

    # Step 2: Merge micro-cues & orphan tails
    merged, merged_count = merge_micro_and_orphan_cues(normed, ncfg)

    # Step 3: Optimize timings (gap chaining + reading-speed lead-out + min_gap)
    optimized, timing_stats = optimize_timings_netflix(merged, ncfg)

    stats = {"merged_cues": merged_count, **timing_stats}
    return optimized, stats


def find_high_cps_outliers(
    cues: list[Cue],
    cps_threshold: float = 13.5,
    max_zh_visual: float = 24.5,
) -> list[dict]:
    """Identify cues whose Chinese text still exceeds Netflix reading speed or line width."""
    outliers: list[dict] = []
    for c in cues:
        dur = max(0.1, c.end - c.start)
        zv = visual_zh_len(c.zh)
        cps = zv / dur
        no_zh = not bool(re.search(r"[\u4e00-\u9fff]", c.zh))
        if cps > cps_threshold or zv > max_zh_visual or no_zh:
            outliers.append(
                {
                    "id": c.id,
                    "dur": round(dur, 2),
                    "zh_cps": round(cps, 1),
                    "zh_len": round(zv, 1),
                    "en": c.en,
                    "zh": c.zh,
                    "reason": (
                        "no_zh"
                        if no_zh
                        else ("high_cps" if cps > cps_threshold else "long_line")
                    ),
                }
            )
    return outliers
