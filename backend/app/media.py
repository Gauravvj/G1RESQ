"""Local offline audio transcription (Whisper) and photo description (Gemma 3n vision).

Both run locally with no cloud APIs:
- Whisper uses faster-whisper on CPU (int8). Its model is downloaded once by
  backend/scripts/setup_models.py; at run time nothing is ever downloaded.
- Photo description reuses the already-local gemma3n:e2b model in Ollama.
"""
from __future__ import annotations

import base64
import gc
import os
import threading
from pathlib import Path

import requests

from g1resq_ai.config import get_settings

WHISPER_MODEL = os.environ.get("G1RESQ_WHISPER_MODEL", "tiny")
WHISPER_DIR = Path(__file__).resolve().parent.parent / "models" / "whisper"
_whisper_lock = threading.Lock()   # one transcription at a time, to protect the RAM budget

VISION_PROMPT = (
    "Describe only observable facts in this emergency photo in 1-2 short sentences. "
    "Mention visible hazards (fire, smoke, flooding, debris, damaged vehicles), "
    "apparent number of people, or injuries if clearly visible. "
    "Do not diagnose medical conditions or invent details."
)


def transcribe_audio_local(audio_path: Path, model_size: str = WHISPER_MODEL) -> dict:
    """Transcribe an audio file offline using faster-whisper on CPU (int8)."""
    from faster_whisper import WhisperModel

    with _whisper_lock:
        try:
            model = WhisperModel(
                model_size, device="cpu", compute_type="int8",
                download_root=str(WHISPER_DIR), local_files_only=True,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Whisper model '{model_size}' is not installed. "
                "Run once with internet: python backend/scripts/setup_models.py"
            ) from exc
        try:
            segments, info = model.transcribe(str(audio_path), beam_size=1, vad_filter=True)
            text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
            return {"transcript": text, "language": getattr(info, "language", "unknown")}
        finally:
            # Release memory immediately so Ollama keeps RAM headroom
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
