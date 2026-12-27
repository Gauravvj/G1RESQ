"""Tests for offline voice transcription and photo analysis upload endpoints."""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.main import create_app
from backend.tests.test_api import _fake_assessor, _wait_ai_done


def _fake_transcribe(path: Path) -> dict:
    assert path.exists()
    return {"transcript": "Help my father is not breathing", "language": "en"}


def _fake_vision(path: Path) -> str:
    assert path.exists()
    return "Smoke rising from a two-story building, one person visible outside."


def test_transcribe_photo_and_link_to_report(tmp_path: Path):
    app = create_app(
        db_path=tmp_path / "media.db",
        assessor_fn=_fake_assessor,
        transcribe_fn=_fake_transcribe,
        vision_fn=_fake_vision,
    )
    with TestClient(app) as client:
        # 1. Audio transcription
        r_aud = client.post(
            "/api/media/transcribe",
            files={"file": ("clip.wav", b"RIFFfakewavdata", "audio/wav")},
        )
        assert r_aud.status_code == 201
        aud = r_aud.json()
        assert aud["transcript"] == "Help my father is not breathing"
        assert aud["language"] == "en"
        aud_id = aud["attachment_id"]

        # 2. Photo upload + vision caption
        r_img = client.post(
            "/api/media/photo",
            files={"file": ("scene.jpg", b"\xff\xd8\xff\xe0fakejpeg", "image/jpeg")},
        )
        assert r_img.status_code == 201
        img = r_img.json()
        assert "Smoke rising" in img["caption"]
        img_id = img["attachment_id"]

        # 3. Serve attachment back
        fetched = client.get(img["url"])
        assert fetched.status_code == 200
        assert fetched.content.startswith(b"\xff\xd8")

        # 4. Link both attachments to a report
        rep = client.post(
            "/api/reports",
            json={"text": aud["transcript"], "attachment_ids": [aud_id, img_id]},
        )
        assert rep.status_code == 201
        rep_id = rep.json()["id"]
        _wait_ai_done(client, rep_id)

        detail = client.get(f"/api/reports/{rep_id}").json()
        assert len(detail["attachments"]) == 2
        types = {a["media_type"] for a in detail["attachments"]}
        assert types == {"audio", "image"}


def test_media_rejects_unsupported_extension(tmp_path: Path):
    app = create_app(
        db_path=tmp_path / "media2.db",
        assessor_fn=_fake_assessor,
        transcribe_fn=_fake_transcribe,
        vision_fn=_fake_vision,
    )
    with TestClient(app) as client:
        bad_aud = client.post(
            "/api/media/transcribe",
            files={"file": ("evil.exe", b"mz", "application/octet-stream")},
        )
        assert bad_aud.status_code == 400

        bad_img = client.post(
            "/api/media/photo",
            files={"file": ("doc.pdf", b"%PDF", "application/pdf")},
        )
        assert bad_img.status_code == 400


def test_failed_transcription_keeps_the_recording(tmp_path: Path):
    def broken(path):
        raise RuntimeError("model missing")

    with TestClient(create_app(db_path=tmp_path / "m3.db", assessor_fn=_fake_assessor, transcribe_fn=broken)) as c:
        r = c.post("/api/media/transcribe", files={"file": ("a.webm", b"audio", "audio/webm")})
        assert r.status_code == 201 and r.json()["transcribe_error"] == "model missing"
        assert c.get(r.json()["url"]).content == b"audio"


def test_uploaded_file_cannot_pose_as_a_web_page(tmp_path: Path):
    with TestClient(create_app(db_path=tmp_path / "m4.db", assessor_fn=_fake_assessor, vision_fn=_fake_vision)) as c:
        r = c.post("/api/media/photo", files={"file": ("x.jpg", b"<script>1</script>", "text/html")})
        got = c.get(r.json()["url"])
        assert got.headers["content-type"] == "image/jpeg"
        assert got.headers["x-content-type-options"] == "nosniff"


def test_photo_is_described_after_triage_and_only_raises_urgency(tmp_path: Path):
    import time

    calls = []

    def assess(text):
        calls.append(text)
        return _fake_assessor("fire" if len(calls) == 1 else "calm")   # second answer is lower

    app = create_app(db_path=tmp_path / "m5.db", assessor_fn=assess, vision_fn=_fake_vision)
    with TestClient(app) as c:
        img = c.post("/api/media/photo?analyze=false", files={"file": ("x.jpg", b"jpg", "image/jpeg")}).json()
        assert img["caption"] == ""
        rid = c.post("/api/reports", json={"text": "look", "attachment_ids": [img["attachment_id"]]}).json()["id"]
        deadline = time.time() + 5
        while time.time() < deadline and len(calls) < 2:
            time.sleep(0.05)
        time.sleep(0.2)
        d = c.get(f"/api/reports/{rid}").json()
        assert "Smoke rising" in d["attachments"][0]["transcript_or_caption"]
        assert len(calls) == 2 and d["urgency"] == "high"


def test_real_decoder_reads_audio(tmp_path: Path):
    """The fake transcriber hid a decoder that failed on every clip."""
    import wave

    from faster_whisper.audio import decode_audio

    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x10" * 16000)
    assert len(decode_audio(str(path))) == 16000
