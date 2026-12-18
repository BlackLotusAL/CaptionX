"""End-to-end processing pipeline for a single YouTube video."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from .asr import (
    extract_youtube_json3,
    load_cues_json,
    save_cues_json,
    transcribe_faster_whisper,
)
from .ass_builder import qa_and_fix_cues, write_bilingual_ass, write_bilingual_srt
from .config import AppConfig
from .db import StateDB
from .download import (
    download_video,
    find_or_fetch_thumbnail,
    generate_cover_variants,
    load_video_metadata,
)
from .notify import notify_result
from .publish import (
    build_fallback_publish_meta,
    generate_publish_meta_llm,
    render_publish_markdown,
)
from .render import burn_hardsub_mp4, mux_softsub_mkv
from .translate import extract_video_terminology, translate_cues_chunked


def safe_filename(name: str, max_len: int = 90) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\r\n]+', "_", name).strip(" ._")
    return cleaned[:max_len] or "video"


def find_source_video(job_dir: Path) -> Path:
    video_path = job_dir / "source.mp4"
    if video_path.exists():
        return video_path
    candidates = [p for p in job_dir.glob("source.*") if p.suffix in {".mp4", ".mkv", ".webm"}]
    if not candidates:
        raise FileNotFoundError(f"No downloaded video file found in {job_dir}")
    return candidates[0]


def process_video(
    video_or_url: str,
    cfg: AppConfig,
    db: StateDB | None = None,
    *,
    asr_engine: str | None = None,
    render_mode: str | None = None,
    llm_backend: str | None = None,
    llm_model: str | None = None,
    skip_download: bool = False,
    video_id_override: str | None = None,
    download_only: bool = False,
    only_asr: bool = False,
    force_asr: bool = False,
    skip_translate: bool = False,
    cpu_encode: bool = False,
) -> dict:
    """Run download -> ASR -> terminology & translation -> QA -> ASS/SRT -> render."""
    asr_mode = asr_engine or cfg.asr.engine
    mode = render_mode or cfg.render.default_mode
    backend = llm_backend or cfg.translation.backend
    model = llm_model if llm_model is not None else cfg.translation.model

    # 1. Download
    if skip_download:
        vid = video_id_override or video_or_url
        job_dir = cfg.paths.work_dir / vid
        if not job_dir.exists():
            raise FileNotFoundError(f"Work directory does not exist: {job_dir}")
    else:
        job_dir = download_video(
            video_or_url,
            dl_cfg=cfg.download,
            work_dir=cfg.paths.work_dir,
        )

    video_id = job_dir.name
    metadata = load_video_metadata(job_dir)
    title = metadata.get("title", video_id)
    upload_date = metadata.get("upload_date", "")
    date_prefix = (
        f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]}"
        if len(upload_date) == 8
        else "undated"
    )

    if db is not None:
        db.ensure_record(
            video_id=video_id,
            title=title,
            channel_id=metadata.get("channel_id", ""),
            channel_name=metadata.get("channel") or metadata.get("uploader") or "",
            url=metadata.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}",
            published_at=date_prefix,
            duration_sec=metadata.get("duration"),
        )
        db.mark_processing(video_id)

    try:
        video_path = find_source_video(job_dir)
        if download_only:
            print(f"[pipeline] --download-only set. Video ready at {video_path}")
            return {"video_id": video_id, "video_path": str(video_path)}

        # 2. ASR
        cues_raw_path = job_dir / f"cues_raw_{asr_mode}.json"
        if cues_raw_path.exists() and not force_asr:
            print(f"[pipeline] Reusing existing raw cues: {cues_raw_path.name}")
            raw_cues = load_cues_json(cues_raw_path)
        else:
            if asr_mode == "youtube":
                raw_cues = extract_youtube_json3(job_dir)
                print(f"[pipeline] Extracted {len(raw_cues)} cues from YouTube json3 captions")
            elif asr_mode == "whisper":
                initial_prompt = f"{title}. Technical AI engineering talk."
                raw_cues, words = transcribe_faster_whisper(
                    video_path,
                    model_size=cfg.asr.whisper_model,
                    device=cfg.asr.device,
                    compute_type=cfg.asr.compute_type,
                    initial_prompt=initial_prompt,
                    language=cfg.asr.language,
                )
                (job_dir / "whisper_words.json").write_text(
                    json.dumps(words, ensure_ascii=False), encoding="utf-8"
                )
            else:
                raise ValueError(f"Unsupported ASR mode: {asr_mode}")
            save_cues_json(raw_cues, cues_raw_path)

        if only_asr:
            print(f"[pipeline] --only-asr set. Raw cues saved to {cues_raw_path}")
            return {"video_id": video_id, "cues_raw_path": str(cues_raw_path)}

        # 3. Terminology extraction + Chunked LLM translation
        term_path = job_dir / "terminology.json"
        bilingual_path = job_dir / f"cues_bilingual_{asr_mode}.json"

        if skip_translate and bilingual_path.exists():
            print(f"[pipeline] Reusing existing bilingual cues: {bilingual_path.name}")
            translated_cues = load_cues_json(bilingual_path)
            terminology = (
                json.loads(term_path.read_text(encoding="utf-8"))
                if term_path.exists()
                else {}
            )
            zh_title = terminology.get("chinese_title") or title
        else:
            terminology = extract_video_terminology(
                metadata,
                raw_cues,
                term_path,
                backend=backend,
                model=model,
            )
            zh_title = terminology.get("chinese_title") or title
            print(f"[pipeline] Chinese title: {zh_title}")

            ckpt_dir = job_dir / f"checkpoints_{asr_mode}"
            translated_cues = translate_cues_chunked(
                raw_cues,
                metadata=metadata,
                terminology=terminology,
                checkpoints_dir=ckpt_dir,
                chunk_size=cfg.translation.chunk_size,
                context_window=cfg.translation.context_window,
                backend=backend,
                model=model,
            )
            save_cues_json(translated_cues, bilingual_path)

        # 4. QA + Netflix post-processing + ASS/SRT
        clean_cues, qa_report = qa_and_fix_cues(
            translated_cues, qa_cfg=cfg.qa, netflix_cfg=cfg.netflix
        )
        save_cues_json(clean_cues, job_dir / f"cues_final_{asr_mode}.json")
        (job_dir / f"qa_report_{asr_mode}.json").write_text(
            json.dumps(qa_report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("[qa] Subtitle QA Report:")
        print(json.dumps(qa_report, ensure_ascii=False, indent=2))

        clean_title = safe_filename(zh_title, max_len=80)
        folder_name = safe_filename(f"{date_prefix} {clean_title}", max_len=95)
        out_dir = cfg.paths.output_dir / folder_name
        subs_dir = out_dir / "subtitles"
        subs_dir.mkdir(parents=True, exist_ok=True)

        # Save both 16:9 and 4:3 cover images (cover_16x9.jpg & cover_4x3.jpg)
        cover_16x9: Path | None = None
        cover_4x3: Path | None = None
        src_thumb = find_or_fetch_thumbnail(job_dir, metadata=metadata)
        if src_thumb and src_thumb.exists():
            cover_16x9, cover_4x3 = generate_cover_variants(src_thumb, out_dir)
            print(f"[pipeline] Saved cover images: {cover_16x9.name}, {cover_4x3.name}")

        # Keep standalone subtitle files inside subtitles/ so PotPlayer won't auto-load
        # external .ass/.srt on top of the embedded MKV subtitle track.
        ass_path = subs_dir / f"{clean_title}.ass"
        srt_path = subs_dir / f"{clean_title}.srt"
        write_bilingual_ass(
            clean_cues, ass_path, title=f"{title} | {zh_title}", style=cfg.subtitle_style
        )
        write_bilingual_srt(clean_cues, srt_path)
        print(f"[pipeline] Wrote subtitles: {ass_path} and {srt_path}")

        # 5. Render (clean human-readable filenames, zero opaque YouTube IDs)
        timings: dict = {}
        if mode in ("soft", "both"):
            mkv_path = out_dir / f"{clean_title}.mkv"
            timings["softsub_sec"] = round(
                mux_softsub_mkv(video_path, ass_path, mkv_path, cover_path=cover_16x9), 2
            )

        if mode in ("hard", "both"):
            mp4_path = out_dir / f"{clean_title} [硬字幕].mp4"
            hard_sec, hard_enc = burn_hardsub_mp4(
                video_path,
                ass_path,
                mp4_path,
                use_nvenc=cfg.render.use_nvenc and not cpu_encode,
                cq=cfg.render.cq,
                preset=cfg.render.preset,
            )
            timings["hardsub_sec"] = round(hard_sec, 2)
            timings["hardsub_encoder"] = hard_enc

        # 6. Generate publishing Markdown (`publish.md`)
        pub_cache = job_dir / "publish_meta.json"
        if pub_cache.exists():
            publish_meta = json.loads(pub_cache.read_text(encoding="utf-8"))
        elif not skip_translate:
            try:
                publish_meta = generate_publish_meta_llm(
                    metadata,
                    terminology,
                    pub_cache,
                    backend=backend,
                    model=model,
                )
            except Exception as exc:
                print(f"[publish] WARNING: LLM publish copy failed ({exc}); using fallback.")
                publish_meta = build_fallback_publish_meta(metadata, terminology)
        else:
            publish_meta = build_fallback_publish_meta(metadata, terminology)

        publish_md_path = render_publish_markdown(
            publish_meta, metadata, out_dir / "publish.md", zh_title=zh_title
        )
        print(f"[pipeline] Wrote publishing guide: {publish_md_path}")

        summary = {
            "video_id": video_id,
            "url": metadata.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}",
            "title": title,
            "chinese_title": zh_title,
            "summary": terminology.get("summary", ""),
            "asr": asr_mode,
            "output_dir": str(out_dir),
            "cover_16x9": str(cover_16x9) if cover_16x9 else "",
            "cover_4x3": str(cover_4x3) if cover_4x3 else "",
            "publish_md": str(publish_md_path),
            "qa": qa_report,
            "timings": timings,
        }
        (out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        if db is not None:
            db.mark_done(
                video_id=video_id,
                chinese_title=zh_title,
                output_dir=str(out_dir),
                qa_passed=bool(qa_report.get("passed", False)),
            )

        notify_result(
            cfg.notify,
            video_id=video_id,
            title=zh_title,
            ok=True,
            output_dir=str(out_dir),
            summary=terminology.get("summary", ""),
        )

        print(f"\n[pipeline] Completed! Outputs saved to: {out_dir}")
        return summary

    except Exception as exc:
        if db is not None:
            db.mark_failed(video_id, str(exc))
        notify_result(
            cfg.notify,
            video_id=video_id,
            title=title,
            ok=False,
            error=str(exc),
        )
        raise


def render_existing_video(
    video_id: str,
    cfg: AppConfig,
    db: StateDB | None = None,
    mode: str = "hard",
    cpu_encode: bool = False,
) -> dict:
    """Re-render softsub MKV or Bilibili hardsub MP4 from already translated bilingual cues."""
    return process_video(
        video_id,
        cfg,
        db=db,
        render_mode=mode,
        skip_download=True,
        video_id_override=video_id,
        skip_translate=True,
        cpu_encode=cpu_encode,
    )
