"""Regression tests for the faults found in the audit: access control, recovery, overrides."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.auth import create_token
from backend.app.main import create_app
from backend.tests.test_api import _auth, _fake_assessor, _make_client, _wait_ai_done
from g1resq_ai.schemas import IncidentAssessment

ROOT = Path(__file__).resolve().parents[2]


def _slow(text):
    time.sleep(0.4)
    return _fake_assessor(text)


def _down(text):
    return IncidentAssessment.fallback(text, "LLM backend error: Cannot reach Ollama. Is it running?")


def _wait_for(check, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError("condition not reached")


# ---------- access control ----------

def test_only_a_coordinator_can_create_staff(tmp_path):
    with _make_client(tmp_path) as c:
        new = {"username": "mallory", "password": "secret1", "role": "coordinator"}
        assert c.post("/api/auth/register", json=new).status_code == 403
        assert c.post("/api/auth/register", json=new, headers=_auth(c)).status_code == 403
        coord = _auth(c, "coordinator1", "coord123")
        assert c.post("/api/auth/register", json=new, headers=coord).status_code == 201


def test_strangers_cannot_read_reports(tmp_path):
    with _make_client(tmp_path) as c:
        rep = c.post("/api/reports", json={"text": "Fire", "reporter_name": "Test Person"}).json()
        assert c.get("/api/reports").status_code == 401
        assert c.get("/api/dispatch/active").status_code == 401
        assert c.get("/api/reports", headers=_auth(c, "citizen1", "citizen123")).json() == []
        seen = c.get(f"/api/reports/{rep['id']}").json()
        assert "audit" not in seen and "reporter_name" not in seen
        assert "audit" in c.get(f"/api/reports/{rep['id']}", headers=_auth(c)).json()


def test_key_from_old_source_code_is_rejected_and_key_survives_restart(tmp_path):
    with _make_client(tmp_path) as c:
        forged = create_token("usr_coord1", "coordinator1", "coordinator", "g1resq-local-offline-dev-secret")
        assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
        for bad in ("x", "a.b", "..", "a.b.c"):
            assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {bad}"}).status_code == 401
        good = _auth(c)
    with _make_client(tmp_path) as c:
        assert c.get("/api/auth/me", headers=good).status_code == 200


def test_websocket_sends_strangers_only_what_they_watch(tmp_path):
    app = create_app(db_path=tmp_path / "ws.db", assessor_fn=_slow)
    with TestClient(app) as c, c.websocket_connect("/ws/reports") as ws:
        c.post("/api/reports", json={"text": "Private fire"})
        mine = c.post("/api/reports", json={"text": "My fire"}).json()
        ws.send_json({"watch": [mine["id"]]})
        assert ws.receive_json()["data"] == {"staff": False}
        msg = ws.receive_json()
        assert msg["data"]["id"] == mine["id"] and "reporter_name" not in msg["data"]


def test_real_server_accepts_websockets(tmp_path):
    """TestClient skips uvicorn, so only a real server shows a missing WebSocket library."""
    from websockets.sync.client import connect

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "G1RESQ_DB_PATH": str(tmp_path / "real.db")}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.app.main:app", "--port", str(port)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        def ready():
            try:
                with connect(f"ws://127.0.0.1:{port}/ws/reports", open_timeout=2) as ws:
                    ws.send("{}")
                    return ws.recv(timeout=2)
            except OSError:
                return None
        assert "ready" in _wait_for(ready, timeout=30)
    finally:
        proc.terminate()
        proc.wait(timeout=10)


# ---------- queue ----------

def test_safety_rules_show_before_the_ai_and_critical_goes_first(tmp_path):
    app = create_app(db_path=tmp_path / "q.db", assessor_fn=_slow)
    with TestClient(app) as c:
        lows = [c.post("/api/reports", json={"text": f"Streetlight {i}"}).json() for i in range(3)]
        crit = c.post("/api/reports", json={"text": "Father is not breathing"}).json()
        assert crit["urgency"] == "critical" and crit["ai_status"] == "queued"
        assert c.get("/api/reports", headers=_auth(c)).json()[0]["id"] == crit["id"]
        _wait_ai_done(c, crit["id"])
        assert c.get(f"/api/reports/{lows[2]['id']}").json()["ai_status"] != "done"


def test_waiting_reports_survive_a_restart(tmp_path):
    db = tmp_path / "r.db"
    with TestClient(create_app(db_path=db, assessor_fn=_slow)) as c:
        ids = [c.post("/api/reports", json={"text": f"Fire {i}"}).json()["id"] for i in range(3)]
    with TestClient(create_app(db_path=db, assessor_fn=_fake_assessor)) as c:
        for i in ids:
            _wait_ai_done(c, i)


def test_ai_outage_is_shown_and_recovers_by_itself(tmp_path):
    state = {"down": True}
    app = create_app(db_path=tmp_path / "o.db", assessor_fn=lambda t: _down(t) if state["down"] else _fake_assessor(t))
    app.state.ai_worker.retry_sec = 0.1
    with TestClient(app) as c:
        staff = _auth(c)
        ids = [c.post("/api/reports", json={"text": t}).json()["id"] for t in ("Streetlight", "Not breathing")]
        get = lambda i: c.get(f"/api/reports/{i}", headers=staff).json()
        _wait_for(lambda: all(get(i)["ai_status"] == "failed" for i in ids))
        a, b = map(get, ids)
        assert a["urgency"] == "high" and b["urgency"] == "critical"
        assert a["ai_urgency"] is None and "Ollama" in a["ai_error"] and a["needs_human_review"]
        time.sleep(0.5)
        assert [x["action"] for x in get(ids[0])["audit"]].count("ai_failed") == 1
        state["down"] = False
        _wait_for(lambda: all(get(i)["ai_status"] == "done" for i in ids))
        assert get(ids[0])["urgency"] == "low" and get(ids[0])["ai_error"] is None


# ---------- human decisions ----------

def test_note_before_ai_finishes_does_not_block_triage(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "n.db", assessor_fn=_slow)) as c:
        rep = c.post("/api/reports", json={"text": "Fire at shop"}).json()
        r = c.patch(f"/api/reports/{rep['id']}/triage", json={"override_notes": "calling"}, headers=_auth(c))
        assert r.json()["human_overridden"] is False
        d = _wait_ai_done(c, rep["id"])
        assert (d["status"], d["urgency"], d["incident_type"]) == ("triaged", "high", "fire")


def test_ai_never_overwrites_a_human_urgency_or_status(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "h.db", assessor_fn=_slow)) as c:
        rep = c.post("/api/reports", json={"text": "Fire at mill", "latitude": 28.6, "longitude": 77.2}).json()
        c.patch(f"/api/reports/{rep['id']}/triage", json={"urgency": "critical"}, headers=_auth(c))
        c.post("/api/dispatch/book", json={"report_id": rep["id"]}, headers=_auth(c))
        d = _wait_ai_done(c, rep["id"])
        assert (d["status"], d["urgency"], d["incident_type"]) == ("dispatched", "critical", "fire")


def test_old_database_is_upgraded_in_place(tmp_path):
    import sqlite3
    db = tmp_path / "test.db"
    with _make_client(tmp_path) as c:
        rep = c.post("/api/reports", json={"text": "Fire"}).json()
        _wait_ai_done(c, rep["id"])
    conn = sqlite3.connect(db)
    for col in ("ai_error", "ai_attempts", "human_fields_json"):
        conn.execute(f"ALTER TABLE reports DROP COLUMN {col}")
    conn.execute("UPDATE reports SET status = 'pending_ai'")
    conn.commit()
    conn.close()
    with _make_client(tmp_path) as c:
        assert c.get(f"/api/reports/{rep['id']}").json()["status"] == "triaged"
