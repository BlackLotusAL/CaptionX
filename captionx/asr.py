"""ASR & transcript extraction: Path A (YouTube captions) and Path B (faster-whisper GPU)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .config import ensure_cuda_dll_paths, find_ffmpeg

# Avoid hf-xet hanging behind local Windows proxies; default to fast mirror if unset
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")


@dataclass
class Cue:
    id: int
    start: float  # seconds
    end: float  # seconds
    en: str
    zh: str = ""


def _clean_text(text: str) -> str:
    text = text.replace("\n", " ").replace("\r", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


_NO_BREAK_AFTER = {
    "a", "an", "the", "and", "or", "but", "so", "for", "nor", "yet",
    "in", "on", "at", "to", "of", "by", "as", "from", "with", "into",
    "about", "over", "under", "between", "through", "during", "without",
    "is", "are", "was", "were", "be", "been", "being", "am", "has", "have", "had",
    "that", "which", "who", "whom", "whose", "this", "these", "those",
    "my", "your", "his", "her", "its", "our", "their",
    "very", "quite", "kind", "sort", "not", "just", "really", "actually",
    "if", "when", "while", "where", "because", "than", "then",
}


def _strip_punct_lower(word: str) -> str:
    return re.sub(r"^[^\w']+|[^\w']+$", "", word).lower()


def group_words_to_cues(
    words: list[dict],
    max_chars: int = 72,
    max_duration: float = 5.5,
    pause_threshold: float = 0.65,
) -> list[Cue]:
    """Group word-level timestamps into natural Netflix-style cues avoiding orphan trailing words."""
    cues: list[Cue] = []
    buf: list[dict] = []

    def emit(items: list[dict]) -> None:
        if not items:
            return
        text = _clean_text("".join(w["word"] for w in items))
        if text:
            cues.append(
                Cue(
                    id=len(cues) + 1,
                    start=round(float(items[0]["start"]), 3),
                    end=round(float(items[-1]["end"]), 3),
                    en=text,
                )
            )

    def flush(allow_backtrack: bool = False) -> None:
        if not buf:
            return
        if allow_backtrack and len(buf) >= 5:
            # Prefer breaking right after punctuation if within last 4 words
            for split_idx in range(len(buf) - 1, max(2, len(buf) - 5), -1):
                if buf[split_idx - 1]["word"].strip().endswith((".", "?", "!", ",", ";", ":")):
                    emit(buf[:split_idx])
                    del buf[:split_idx]
                    return
            # Otherwise pull back over dangling prepositions/conjunctions/articles
            split_idx = len(buf)
            while split_idx > 3 and _strip_punct_lower(buf[split_idx - 1]["word"]) in _NO_BREAK_AFTER:
                split_idx -= 1
            if split_idx < len(buf):
                emit(buf[:split_idx])
                del buf[:split_idx]
                return
        emit(buf)
        buf.clear()

    for w in words:
        w_text = w.get("word", "")
        if not w_text.strip():
            continue

        if buf:
            gap = float(w["start"]) - float(buf[-1]["end"])
            cur_text = _clean_text("".join(x["word"] for x in buf))
            cur_dur = float(w["end"]) - float(buf[0]["start"])
            prev_word = buf[-1]["word"].strip()

            ends_sentence = prev_word.endswith((".", "?", "!"))
            ends_clause = prev_word.endswith((",", ";", ":"))
            if gap >= pause_threshold:
                flush(allow_backtrack=False)
            elif ends_sentence and len(cur_text) >= 16:
                flush(allow_backtrack=False)
            elif ends_clause and (len(cur_text) >= 38 or cur_dur >= 3.5):
                flush(allow_backtrack=False)
            elif len(cur_text) + len(w_text) > max_chars or cur_dur > max_duration:
                flush(allow_backtrack=True)

        buf.append(w)

    flush(allow_backtrack=False)

    # Post-pass: consolidate tiny orphan-tail / micro cues (< 0.85s or <= 16 chars)
    # with their closest natural neighbor when combined length & duration stay within Netflix limits.
    consolidated: list[Cue] = []
    for c in cues:
        if consolidated:
            prev = consolidated[-1]
            gap = c.start - prev.end
            cur_dur = c.end - c.start
            prev_dur = prev.end - prev.start
            combined_en = f"{prev.en} {c.en}".strip()
            combined_dur = c.end - prev.start
            is_cur_orphan = cur_dur < 0.85 or len(c.en) <= 16
            is_prev_micro = prev_dur < 0.85 or len(prev.en) <= 14
            prev_ended_sentence = prev.en.endswith((".", "?", "!"))

            if (
                gap <= 0.50
                and combined_dur <= 6.2
                and len(combined_en) <= max_chars + 6
                and ((is_cur_orphan and not prev_ended_sentence) or is_prev_micro)
            ):
                consolidated[-1] = Cue(
                    id=prev.id,
                    start=prev.start,
                    end=max(prev.end, c.end),
                    en=combined_en,
                )
                continue
        consolidated.append(Cue(id=len(consolidated) + 1, start=c.start, end=c.end, en=c.en))

    return consolidated


def extract_youtube_json3(job_dir: Path) -> list[Cue]:
    """Path A: Parse YouTube json3 subtitle file with word-level offsets into clean cues."""
    candidates = sorted(job_dir.glob("*.en*.json3"))
    if not candidates:
        raise FileNotFoundError(f"No YouTube .en*.json3 subtitle found in {job_dir}")

    # Prefer manual en over auto if multiple exist (exact source.en.json3 first)
    json3_path = candidates[0]
    for c in candidates:
        if c.name.endswith(".en.json3"):
            json3_path = c
            break

    data = json.loads(json3_path.read_text(encoding="utf-8"))
    words: list[dict] = []

    for event in data.get("events", []):
        t_start_ms = event.get("tStartMs")
        d_dur_ms = event.get("dDurationMs", 0)
        segs = event.get("segs")
        if t_start_ms is None or not segs:
            continue

        event_start = t_start_ms / 1000.0
        event_end = (t_start_ms + d_dur_ms) / 1000.0

        valid_segs = [s for s in segs if s.get("utf8", "").strip()]
        if not valid_segs:
            continue

        for i, seg in enumerate(valid_segs):
            txt = seg.get("utf8", "")
            offset_ms = seg.get("tOffsetMs", 0)
            w_start = event_start + offset_ms / 1000.0
            if i + 1 < len(valid_segs) and "tOffsetMs" in valid_segs[i + 1]:
                w_end = event_start + valid_segs[i + 1]["tOffsetMs"] / 1000.0
            else:
                w_end = max(w_start + 0.25, min(event_end, w_start + 0.8))

            # Ensure space separation when joining
            if not txt.startswith(" ") and words:
                txt = " " + txt
            words.append({"word": txt, "start": w_start, "end": w_end})

    # Re-clamp word end times to not exceed next word's start
    for i in range(len(words) - 1):
        if words[i]["end"] > words[i + 1]["start"]:
            words[i]["end"] = max(words[i]["start"] + 0.05, words[i + 1]["start"])

    cues = group_words_to_cues(words, max_chars=72, max_duration=5.5, pause_threshold=0.7)
    return cues


def _decode_audio_ffmpeg(media_path: Path, sample_rate: int = 16000) -> np.ndarray:
    """Decode media audio track to 16kHz mono float32 numpy array using FFmpeg (avoids PyAV 19 API break)."""
    ffmpeg = find_ffmpeg()
    cmd = [
        ffmpeg,
        "-nostdin",
        "-threads",
        "0",
        "-i",
        str(media_path),
        "-f",
        "f32le",
        "-ac",
        "1",
        "-acodec",
        "pcm_f32le",
        "-ar",
        str(sample_rate),
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=True)
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def transcribe_faster_whisper(
    media_path: Path,
    model_size: str = "large-v3-turbo",
    device: str = "cuda",
    compute_type: str = "float16",
    initial_prompt: str | None = None,
    language: str = "en",
) -> tuple[list[Cue], list[dict]]:
    """Path B: Run faster-whisper locally on GPU with word-level timestamps and VAD."""
    ensure_cuda_dll_paths()
    from faster_whisper import WhisperModel

    t0 = time.time()
    print(f"[asr] Loading faster-whisper model={model_size} device={device} compute_type={compute_type}")
    try:
        try:
            model = WhisperModel(
                model_size, device=device, compute_type=compute_type, local_files_only=True
            )
        except Exception:
            model = WhisperModel(model_size, device=device, compute_type=compute_type)
    except Exception as exc:
        if device == "cuda":
            print(f"[asr] CUDA init failed ({exc}); falling back to CPU int8...")
            model = WhisperModel(model_size, device="cpu", compute_type="int8")
        else:
            raise

    print(f"[asr] Decoding 16kHz mono audio via FFmpeg from {media_path.name} ...")
    audio = _decode_audio_ffmpeg(media_path, sample_rate=16000)
    print(f"[asr] Audio decoded ({len(audio) / 16000:.1f}s). Running Whisper on {device} ...")

    segments_gen, info = model.transcribe(
        audio,
        language=language,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400},
        word_timestamps=True,
        initial_prompt=initial_prompt,
    )

    words: list[dict] = []
    raw_segments: list[dict] = []
    for seg in segments_gen:
        raw_segments.append(
            {
                "start": round(seg.start, 3),
                "end": round(seg.end, 3),
                "text": seg.text.strip(),
            }
        )
        if seg.words:
            for w in seg.words:
                words.append(
                    {
                        "word": w.word,
                        "start": round(w.start, 3),
                        "end": round(w.end, 3),
                        "prob": round(w.probability, 3),
                    }
                )
        else:
            words.append({"word": " " + seg.text.strip(), "start": seg.start, "end": seg.end})

    elapsed = time.time() - t0
    print(
        f"[asr] Done in {elapsed:.1f}s | audio={info.duration:.1f}s "
        f"| segments={len(raw_segments)} | words={len(words)}"
    )

    cues = group_words_to_cues(words, max_chars=70, max_duration=5.2, pause_threshold=0.65)
    return cues, words


def save_cues_json(cues: list[Cue], path: Path) -> None:
    path.write_text(
        json.dumps([asdict(c) for c in cues], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_cues_json(path: Path) -> list[Cue]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [Cue(**item) for item in data]
