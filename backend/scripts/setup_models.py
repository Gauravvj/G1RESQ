"""Download the Whisper speech model once (about 75 MB for "tiny"). Needs internet.

    python backend/scripts/setup_models.py
Choose another size with G1RESQ_WHISPER_MODEL=base (or small): better, but slower.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from faster_whisper import download_model   # noqa: E402

from backend.app.media import WHISPER_DIR, WHISPER_MODEL   # noqa: E402

if __name__ == "__main__":
    WHISPER_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Whisper '{WHISPER_MODEL}':", download_model(WHISPER_MODEL, cache_dir=str(WHISPER_DIR)))
