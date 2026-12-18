"""Gemini CLI-powered terminology extraction, ASR proofreading, and bilingual translation."""

from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import asdict
from pathlib import Path

from json_repair import repair_json

from .asr import Cue
from .config import find_agy_cli, find_gemini_cli, load_glossary


def _extract_json_payload(raw_stdout: str) -> str:
    """Extract model text from `agy` / `gemini` JSON output, then strip markdown fences."""
    text = raw_stdout.strip()
    try:
        outer = json.loads(text)
        if isinstance(outer, dict):
            for key in ("response", "result", "text", "output"):
                if key in outer and isinstance(outer[key], str):
                    text = outer[key].strip()
                    break
    except json.JSONDecodeError:
        start_idx = text.find("{")
        if start_idx != -1:
            try:
                outer = json.loads(text[start_idx:])
                if isinstance(outer, dict):
                    for key in ("response", "result", "text", "output"):
                        if key in outer and isinstance(outer[key], str):
                            text = outer[key].strip()
                            break
            except json.JSONDecodeError:
                pass

    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    return text


def call_llm_cli(
    prompt_body: str,
    backend: str = "agy",
    model: str | None = None,
    timeout_sec: int = 240,
    retries: int = 3,
) -> str:
    """Invoke headless Antigravity CLI (`agy`) or Gemini CLI passing the full prompt over stdin."""
    if backend == "agy":
        exe = find_agy_cli()
        cmd = [
            exe,
            "--output-format",
            "json",
            "--disable-slash-commands",
            "--print-timeout",
            f"{timeout_sec}s",
        ]
        if model:
            cmd.extend(["--model", model])
        cmd.extend(["-p", prompt_body])
        stdin_payload = None
    elif backend == "gemini":
        exe = find_gemini_cli()
        cmd = [
            exe,
            "-p",
            "Follow the instructions provided via stdin strictly. Do NOT call any tools or read/write files. Output ONLY valid JSON.",
            "-o",
            "json",
        ]
        if model:
            cmd.extend(["-m", model])
        stdin_payload = prompt_body
    else:
        raise ValueError(f"Unsupported LLM CLI backend: {backend}")

    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            proc = subprocess.run(
                cmd,
                input=stdin_payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
            if proc.returncode != 0:
                stderr_snippet = (proc.stderr or proc.stdout or "").strip()[:500]
                raise RuntimeError(
                    f"{backend} CLI exited with code {proc.returncode}: {stderr_snippet}"
                )
            return _extract_json_payload(proc.stdout)
        except Exception as exc:
            last_err = exc
            wait = min(30, 4 * attempt)
            print(f"[translate] {backend} CLI attempt {attempt}/{retries} failed: {exc}")
            if attempt < retries:
                print(f"[translate] Retrying in {wait}s...")
                time.sleep(wait)

    raise RuntimeError(f"{backend} CLI failed after {retries} attempts: {last_err}")


def extract_video_terminology(
    metadata: dict,
    cues: list[Cue],
    cache_path: Path,
    backend: str = "agy",
    model: str | None = None,
) -> dict:
    """Use Gemini CLI to extract video-specific proper nouns, speakers, and ASR error fixes."""
    if cache_path.exists():
        print(f"[translate] Loaded cached terminology from {cache_path.name}")
        return json.loads(cache_path.read_text(encoding="utf-8"))

    title = metadata.get("title", "")
    channel = metadata.get("channel") or metadata.get("uploader") or ""
    description = (metadata.get("description") or "")[:3000]
    chapters = metadata.get("chapters") or []
    chapters_str = "\n".join(
        f"- {c.get('title', '')}" for c in chapters if isinstance(c, dict)
    )
    sample_transcript = " ".join(c.en for c in cues[:180])[:5000]
    base_glossary = load_glossary()

    prompt = f"""You are a senior AI Engineering technical translator and subtitle proofreader.
Analyze the following YouTube technical talk metadata and transcript excerpt, and produce a concise JSON terminology guide for proofreading ASR errors and translating English subtitles into natural, accurate Simplified Chinese.

Video Title: {title}
Channel: {channel}
Chapters:
{chapters_str or "(none)"}

Description:
{description}

Base Glossary:
{base_glossary}

Transcript Excerpt:
{sample_transcript}

Return ONLY a valid JSON object with this exact schema:
{{
  "chinese_title": "Natural Chinese title for this talk",
  "summary": "2-sentence Chinese summary of the talk",
  "terms": [
    {{"en": "Term or Person Name", "zh": "Preferred Chinese translation or keep English", "asr_variants": ["possible ASR mishearing"]}}
  ]
}}
"""
    print(f"[translate] Extracting video-specific terminology via {backend} CLI...")
    raw = call_llm_cli(prompt, backend=backend, model=model, timeout_sec=180)
    parsed = json.loads(repair_json(raw))
    cache_path.write_text(
        json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return parsed


def translate_cues_chunked(
    cues: list[Cue],
    metadata: dict,
    terminology: dict,
    checkpoints_dir: Path,
    chunk_size: int = 45,
    context_window: int = 4,
    backend: str = "agy",
    model: str | None = None,
) -> list[Cue]:
    """Proofread English ASR text and translate to Simplified Chinese in checkpointed chunks."""
    checkpoints_dir.mkdir(parents=True, exist_ok=True)

    title = metadata.get("title", "")
    base_glossary = load_glossary()
    video_terms = json.dumps(terminology.get("terms", []), ensure_ascii=False)

    translated_map: dict[int, tuple[str, str]] = {}
    total_chunks = (len(cues) + chunk_size - 1) // chunk_size

    for chunk_idx in range(total_chunks):
        start_i = chunk_idx * chunk_size
        end_i = min(len(cues), start_i + chunk_size)
        chunk_cues = cues[start_i:end_i]
        ckpt_file = checkpoints_dir / f"chunk_{chunk_idx:03d}.json"

        if ckpt_file.exists():
            saved = json.loads(ckpt_file.read_text(encoding="utf-8"))
            for item in saved:
                translated_map[int(item["id"])] = (
                    str(item["en"]).strip(),
                    str(item["zh"]).strip(),
                )
            print(
                f"[translate] Chunk {chunk_idx + 1}/{total_chunks} loaded from checkpoint ({len(saved)} cues)"
            )
            continue

        prev_ctx = cues[max(0, start_i - context_window) : start_i]
        next_ctx = cues[end_i : min(len(cues), end_i + context_window)]

        prev_block = "\n".join(f"[{c.id}] {c.en}" for c in prev_ctx) or "(start of video)"
        next_block = "\n".join(f"[{c.id}] {c.en}" for c in next_ctx) or "(end of video)"
        target_items = [
            {"id": c.id, "dur": round(max(0.2, c.end - c.start), 2), "en": c.en}
            for c in chunk_cues
        ]

        prompt = f"""You are a top-tier bilingual technical subtitle editor specializing in AI Engineering talks (AI Engineer / Anthropic / OpenAI), strictly following the Netflix Simplified Chinese Timed Text Style Guide.

Task:
For EVERY cue in `TARGET_CUES`, perform two operations:
1. **Proofread English (`en`)**: Fix obvious ASR errors, capitalization, punctuation, and technical terms using the video context and terminology below. Keep wording faithful to what was spoken.
2. **Translate to Simplified Chinese (`zh`)** (Netflix Timed Text Standard):
   - **No trailing `。` or `，`**: Do NOT put a Chinese period `。` or comma `，` at the end of a cue (keep expressive `？`, `！`, `……`, `——`). If a cue contains two separate sentences, separate them with a single space ` ` instead of `。`.
   - **Reading Speed (CPS) & Conciseness**: Check each cue's `dur` (seconds). Target <= 11–12 Chinese visual characters per second and <= 22 visual characters per cue! For short/fast cues (`dur < 1.3s`), translate concisely and idiomatically — never stuff parenthetical explanations into brief cues.
   - **Terminology & Typography**: Preserve natural English engineering terms (Agent, Harness, Lean, MCP, Claude, Anthropic, SQL, Git, Eval, Token, Prompt, API) with a single space around English words/digits (盘古之白); use Chinese quotes `“...”` instead of ASCII quotes.
   - Use `PREV_CONTEXT` / `NEXT_CONTEXT` for cross-cue continuity while keeping each cue aligned to its own spoken segment.
   - CRITICAL: Return an item for EVERY single `id` in `TARGET_CUES`, with the exact same `id` integers. Do NOT merge, drop, or reorder IDs.

Video Title: {title}
Video Summary: {terminology.get("summary", "")}

Base Glossary:
{base_glossary}

Video-Specific Terminology:
{video_terms}

PREV_CONTEXT (for continuity only, do NOT output):
{prev_block}

NEXT_CONTEXT (for continuity only, do NOT output):
{next_block}

TARGET_CUES (output proofread `en` and translated `zh` for every item):
{json.dumps(target_items, ensure_ascii=False, indent=2)}

Return ONLY a valid JSON array matching this exact schema:
[
  {{"id": 1, "en": "Corrected English subtitle", "zh": "地道简洁的中文字幕"}}
]
"""
        t0 = time.time()
        print(
            f"[translate] Chunk {chunk_idx + 1}/{total_chunks} (cues {chunk_cues[0].id}-{chunk_cues[-1].id})..."
        )
        raw = call_llm_cli(prompt, backend=backend, model=model, timeout_sec=240)
        parsed = json.loads(repair_json(raw))

        if isinstance(parsed, dict):
            # Unwrap if model wrapped array inside an object
            for v in parsed.values():
                if isinstance(v, list):
                    parsed = v
                    break

        if not isinstance(parsed, list):
            raise ValueError(f"Expected JSON array for chunk {chunk_idx}, got {type(parsed)}")

        by_id: dict[int, dict] = {}
        for item in parsed:
            if isinstance(item, dict) and "id" in item:
                by_id[int(item["id"])] = item

        normalized_chunk: list[dict] = []
        missing_ids: list[int] = []
        for c in chunk_cues:
            if c.id in by_id:
                en_fixed = str(by_id[c.id].get("en", c.en)).strip() or c.en
                zh_trans = str(by_id[c.id].get("zh", "")).strip()
                normalized_chunk.append({"id": c.id, "en": en_fixed, "zh": zh_trans})
                translated_map[c.id] = (en_fixed, zh_trans)
            else:
                missing_ids.append(c.id)
                normalized_chunk.append({"id": c.id, "en": c.en, "zh": ""})
                translated_map[c.id] = (c.en, "")

        if missing_ids:
            print(f"[translate] WARNING: chunk {chunk_idx + 1} missing IDs: {missing_ids}")

        ckpt_file.write_text(
            json.dumps(normalized_chunk, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(
            f"[translate] Chunk {chunk_idx + 1}/{total_chunks} saved in {time.time() - t0:.1f}s"
        )

    result: list[Cue] = []
    for c in cues:
        en_fixed, zh_trans = translated_map.get(c.id, (c.en, ""))
        result.append(Cue(id=c.id, start=c.start, end=c.end, en=en_fixed, zh=zh_trans))
    return result
