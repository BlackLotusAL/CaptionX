"""Build PPT-friendly bilingual ASS/SRT subtitles and run Netflix-standard QA checks."""

from __future__ import annotations

import re
from dataclasses import asdict
from pathlib import Path

import pysubs2

from .asr import Cue
from .config import NetflixStyleConfig, QaConfig, SubtitleStyleConfig
from .netflix import NetflixConfig, apply_netflix_postprocess, visual_zh_len


def _build_ass_header(title: str, style: SubtitleStyleConfig) -> str:
    safe_title = title.replace("\n", " ")
    return f"""[Script Info]
Title: {safe_title}
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Zh,{style.zh_font},{style.zh_size},{style.zh_color},&H000000FF,{style.box_color},&H00000000,-1,0,0,0,100,100,0.5,0,3,{style.zh_outline},0,2,{style.margin_lr},{style.margin_lr},{style.margin_v},1
Style: En,{style.en_font},{style.en_size},{style.en_color},&H000000FF,{style.box_color},&H00000000,0,0,0,0,100,100,0.2,0,3,{style.en_outline},0,2,{style.margin_lr},{style.margin_lr},{style.margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _fmt_ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    cs_total = int(round(seconds * 100))
    cs = cs_total % 100
    s_total = cs_total // 100
    s = s_total % 60
    m_total = s_total // 60
    m = m_total % 60
    h = m_total // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass(text: str) -> str:
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}").strip()


def _has_chinese(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def qa_and_fix_cues(
    cues: list[Cue],
    qa_cfg: QaConfig | None = None,
    netflix_cfg: NetflixStyleConfig | None = None,
) -> tuple[list[Cue], dict]:
    """Run Netflix post-processing (typography, micro-cue merge, timing) and emit detailed QA report."""
    cfg = qa_cfg or QaConfig()
    ncfg = NetflixConfig(**asdict(netflix_cfg)) if netflix_cfg else NetflixConfig()

    fixed, pp_stats = apply_netflix_postprocess(cues, ncfg)

    total = len(fixed)
    if total == 0:
        return fixed, {"total_cues": 0, "passed": False}

    durs = [c.end - c.start for c in fixed]
    gaps = [fixed[i].start - fixed[i - 1].end for i in range(1, total)]
    zh_cps_list = [visual_zh_len(c.zh) / max(0.1, c.end - c.start) for c in fixed]
    en_cps_list = [len(c.en.strip()) / max(0.1, c.end - c.start) for c in fixed]
    zh_len_list = [visual_zh_len(c.zh) for c in fixed]
    en_len_list = [len(c.en.strip()) for c in fixed]

    missing_zh = sum(1 for c in fixed if not c.zh.strip() or not _has_chinese(c.zh))
    missing_ratio = round(missing_zh / total, 4)
    min_dur_viol = sum(1 for d in durs if d < ncfg.min_duration - 0.005)
    max_dur_viol = sum(1 for d in durs if d > ncfg.max_duration + 0.01)
    zh_cps_gt_12 = sum(1 for x in zh_cps_list if x > ncfg.target_zh_cps)
    zh_cps_gt_15 = sum(1 for x in zh_cps_list if x > ncfg.hard_zh_cps)
    long_zh = sum(1 for x in zh_len_list if x > ncfg.max_zh_visual_len)
    long_en = sum(1 for x in en_len_list if x > cfg.max_en_chars_warn)
    overlaps_or_touch = sum(1 for g in gaps if g < ncfg.min_gap - 0.005)
    flash_gaps = sum(1 for g in gaps if ncfg.min_gap + 0.005 < g < ncfg.chain_gap_max)
    trailing_punc = sum(1 for c in fixed if c.zh.strip().endswith(("。", "，", ",", ".")))

    report = {
        "total_cues": total,
        "postprocess": pp_stats,
        "missing_or_non_chinese_zh": missing_zh,
        "missing_zh_ratio": missing_ratio,
        "duration_lt_0.833s": min_dur_viol,
        "duration_gt_7.0s": max_dur_viol,
        "zh_cps_gt_12": zh_cps_gt_12,
        "zh_cps_gt_15": zh_cps_gt_15,
        "zh_cps_p90": round(sorted(zh_cps_list)[int(total * 0.9)], 1),
        "zh_cps_max": round(max(zh_cps_list), 1),
        "en_cps_p90": round(sorted(en_cps_list)[int(total * 0.9)], 1),
        "zh_len_gt_24v": long_zh,
        "en_len_gt_80": long_en,
        "overlaps_or_touch": overlaps_or_touch,
        "flash_gaps_50_450ms": flash_gaps,
        "trailing_zh_punc": trailing_punc,
        "passed": (
            missing_ratio < cfg.max_missing_zh_ratio
            and overlaps_or_touch == 0
            and max_dur_viol == 0
        ),
    }
    return fixed, report


def write_bilingual_ass(
    cues: list[Cue],
    out_path: Path,
    title: str = "CaptionX",
    style: SubtitleStyleConfig | None = None,
) -> None:
    """Write PPT-friendly ASS bilingual subtitle (Chinese on top, English below, semi-transparent box)."""
    st = style or SubtitleStyleConfig()
    lines = [_build_ass_header(title=title, style=st)]
    for c in cues:
        start_s = _fmt_ass_time(c.start)
        end_s = _fmt_ass_time(c.end)
        zh = _escape_ass(c.zh)
        en = _escape_ass(c.en)
        if zh and en:
            payload = f"{zh}\\N{{\\rEn}}{en}"
        elif zh:
            payload = zh
        else:
            payload = f"{{\\rEn}}{en}"
        lines.append(f"Dialogue: 0,{start_s},{end_s},Zh,,0,0,0,,{payload}\n")

    out_path.write_text("".join(lines), encoding="utf-8-sig")


def write_bilingual_srt(cues: list[Cue], out_path: Path) -> None:
    """Write standard bilingual SRT (Chinese line 1, English line 2)."""
    subs = pysubs2.SSAFile()
    for c in cues:
        text = f"{c.zh.strip()}\n{c.en.strip()}" if c.zh.strip() else c.en.strip()
        subs.append(
            pysubs2.SSAEvent(
                start=int(round(c.start * 1000)),
                end=int(round(c.end * 1000)),
                text=text,
            )
        )
    subs.save(str(out_path), encoding="utf-8")
