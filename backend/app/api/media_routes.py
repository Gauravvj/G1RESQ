"""Media upload routes: offline voice transcription and emergency photo analysis."""
from __future__ import annotations

import asyncio
import logging
import secrets
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse

from ..db import get_connection, utc_now

log = logging.getLogger("g1resq.media")
router = APIRouter(prefix="/api/media", tags=["media"])

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB

# The type sent back to browsers comes from this list, never from the uploader:
# a "photo" declared as text/html would run as a web page.
AUDIO_TYPES = {".webm": "audio/webm", ".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def _upload_dir(db_path: Path) -> Path:
    d = db_path.parent / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_ext(filename: str, fallback: str) -> str:
    ext = Path(filename or "").suffix.lower()
    return ext if ext else fallback


@router.post("/transcribe", status_code=status.HTTP_201_CREATED)
async def upload_and_transcribe(request: Request, file: UploadFile = File(...)):
    ext = _safe_ext(file.filename or "", ".webm")
    if ext not in AUDIO_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported audio format '{ext}'. Allowed: {sorted(AUDIO_TYPES)}",
        )

    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Audio file is empty")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Audio file exceeds 10 MB")

    att_id = f"att_{secrets.token_hex(16)}"
    storage_path = _upload_dir(request.app.state.db_path) / f"{att_id}{ext}"
    storage_path.write_bytes(data)

    result: dict = {}
    transcribe_error = ""
    try:
        result = await asyncio.to_thread(request.app.state.transcribe_fn, storage_path)
    except Exception as exc:
        # Keep the recording: staff can still listen to it
        log.exception("Transcription failed")
        transcribe_error = str(exc)

    transcript = (result.get("transcript") or "").strip()
    language = result.get("language") or "unknown"
    now = utc_now()

    conn = get_connection(request.app.state.db_path)
    try:
        conn.execute(
            """
            INSERT INTO attachments (
                id, report_id, media_type, filename, mime_type,
                storage_path, size_bytes, transcript_or_caption, created_at
            ) VALUES (?, NULL, 'audio', ?, ?, ?, ?, ?, ?)
            """,
            (
                att_id,
                file.filename or f"{att_id}{ext}",
                AUDIO_TYPES[ext],
                str(storage_path),
                len(data),
                transcript,
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    resp = {
        "attachment_id": att_id,
        "media_type": "audio",
        "filename": file.filename or f"{att_id}{ext}",
        "transcript": transcript,
        "language": language,
        "url": f"/api/media/{att_id}",
    }
    if transcribe_error:
        resp["transcribe_error"] = transcribe_error
    return resp


@router.post("/photo", status_code=status.HTTP_201_CREATED)
async def upload_and_analyze_photo(request: Request, file: UploadFile = File(...), analyze: bool = True):
    """With analyze=false the photo is stored at once and described later by the AI queue."""
    ext = _safe_ext(file.filename or "", ".jpg")
    if ext not in IMAGE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported image format '{ext}'. Allowed: {sorted(IMAGE_TYPES)}",
        )

    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Image file is empty")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Image file exceeds 10 MB")

    att_id = f"att_{secrets.token_hex(16)}"
    storage_path = _upload_dir(request.app.state.db_path) / f"{att_id}{ext}"
    storage_path.write_bytes(data)

    caption = ""
    caption_error = ""
    try:
        if analyze:
            caption = (await asyncio.to_thread(request.app.state.vision_fn, storage_path) or "").strip()
    except Exception as exc:
        # Keep the photo even if Ollama vision is temporarily offline
        caption_error = str(exc)

    now = utc_now()
    conn = get_connection(request.app.state.db_path)
    try:
        conn.execute(
            """
            INSERT INTO attachments (
                id, report_id, media_type, filename, mime_type,
                storage_path, size_bytes, transcript_or_caption, created_at
            ) VALUES (?, NULL, 'image', ?, ?, ?, ?, ?, ?)
            """,
            (
                att_id,
                file.filename or f"{att_id}{ext}",
                IMAGE_TYPES[ext],
                str(storage_path),
                len(data),
                caption,
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    resp = {
        "attachment_id": att_id,
        "media_type": "image",
        "filename": file.filename or f"{att_id}{ext}",
        "caption": caption,
        "url": f"/api/media/{att_id}",
    }
    if caption_error:
        resp["caption_error"] = caption_error
    return resp


@router.get("/{attachment_id}")
def get_attachment(attachment_id: str, request: Request):
    conn = get_connection(request.app.state.db_path)
    try:
        row = conn.execute(
            "SELECT storage_path FROM attachments WHERE id = ?",
            (attachment_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found")

    path = Path(row["storage_path"])
    if not path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attachment file missing")

    mime = {**AUDIO_TYPES, **IMAGE_TYPES}.get(path.suffix, "application/octet-stream")
    return FileResponse(path, media_type=mime, headers={"X-Content-Type-Options": "nosniff"})
