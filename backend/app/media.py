"""Local offline audio transcription (Whisper) and photo analysis (Gemma 3n vision).

Both run locally with no cloud APIs:
- Whisper uses faster-whisper 'tiny' (int8, CPU) and is unloaded after use to
  stay well within the 8 GB RAM budget alongside Ollama.
- Photo analysis reuses the already-local gemma3n:e2b model in Ollama.
"""
from __future__ import annotations

import base64
import gc
from pathlib import Path

import requests

from g1resq_ai.config import get_settings

VISION_PROMPT = (
    "Describe only observable facts in this emergency photo in 1-2 short sentences. "
    "Mention visible hazards (fire, smoke, flooding, debris, damaged vehicles), "
    "apparent number of people, or injuries if clearly visible. "
    "Do not diagnose medical conditions or invent details."
)


def transcribe_audio_local(audio_path: Path, model_size: str = "tiny") -> dict:
    """Transcribe an audio file offline using faster-whisper on CPU (int8)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError(
            "faster-whisper is not installed. Run: pip install faster-whisper"
        ) from exc

    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    try:
        segments, info = model.transcribe(str(audio_path), beam_size=1, vad_filter=True)
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
        return {
            "transcript": text,
            "language": getattr(info, "language", "unknown"),
        }
    finally:
        # Release CTranslate2 memory immediately so Ollama keeps RAM headroom
        del model
        gc.collect()


def analyze_photo_local(image_path: Path) -> str:
    """Describe an uploaded emergency photo using local Ollama gemma3n:e2b vision."""
    s = get_settings()
    img_b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    payload = {
        "model": s.model_name,
        "messages": [
            {
                "role": "user",
                "content": VISION_PROMPT,
                "images": [img_b64],
            }
        ],
        "stream": False,
        "keep_alive": s.keep_alive,
        "options": {"temperature": 0.0, "num_ctx": s.num_ctx, "num_predict": 120},
    }
    try:
        resp = requests.post(
            f"{s.ollama_url}/api/chat", json=payload, timeout=s.request_timeout_sec
        )
        resp.raise_for_status()
        data = resp.json()
        return (data.get("message", {}).get("content") or "").strip()
    except requests.RequestException as exc:
        raise RuntimeError(f"Ollama vision unavailable: {exc}") from exc
