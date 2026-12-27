"""Backend API tests (auth, roles, reports, AI queue, human override, WebSockets)."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.main import create_app
from g1resq_ai.schemas import IncidentAssessment


def _fake_assessor(text: str) -> IncidentAssessment:
    low = text.lower()
    if "not breathing" in low:
        urgency, itype, floor, flags = "critical", "medical", "critical", ["not_breathing: not breathing"]
    elif "fire" in low:
        urgency, itype, floor, flags = "high", "fire", "high", ["fire_spreading: fire"]
    else:
        urgency, itype, floor, flags = "low", "other", None, []

    return IncidentAssessment(
        report_text=text,
        incident_type=itype,
        urgency=urgency,
        llm_urgency=urgency,
        rule_urgency_floor=floor,
        red_flags=flags,
        people_affected=1 if urgency != "low" else 0,
        injuries="critical" if urgency == "critical" else None,
        location="Sector 5",
        missing_info=[],
        summary=f"{itype.capitalize()}: assessed.",
        evidence=["not breathing"] if "not breathing" in low else [],
        unsupported_evidence=[],
        needs_human_review=urgency in ("critical", "high"),
        fallback_used=False,
        notes=[],
        gate_flags=[],
        llm_model="fake-test",
        prompt_version="triage_v3",
        latency_sec=0.01,
    )


def _make_client(tmp_path: Path) -> TestClient:
    app = create_app(db_path=tmp_path / "test.db", assessor_fn=_fake_assessor)
    return TestClient(app)


def _wait_ai_done(client: TestClient, report_id: str, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(f"/api/reports/{report_id}").json()
        if data["ai_status"] == "done":
            return data
        time.sleep(0.05)
    raise AssertionError(f"Report {report_id} did not finish AI processing")


def _auth(client: TestClient, username: str = "responder1", password: str = "responder123") -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_health_and_demo_login(tmp_path: Path):
    with _make_client(tmp_path) as client:
        r = client.get("/api/health")
        assert r.status_code == 200 and r.json()["status"] == "ok"

        login = client.post("/api/auth/login", json={"username": "responder1", "password": "responder123"})
        assert login.status_code == 200
        token = login.json()["access_token"]
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 200 and me.json()["role"] == "responder"


def test_register_and_duplicate_conflict(tmp_path: Path):
    with _make_client(tmp_path) as client:
        r1 = client.post("/api/auth/register", json={"username": "alice", "password": "secret", "role": "citizen"})
        assert r1.status_code == 201
        r2 = client.post("/api/auth/register", json={"username": "alice", "password": "secret", "role": "citizen"})
        assert r2.status_code == 409


def test_submit_queue_sort_and_idempotency(tmp_path: Path):
    with _make_client(tmp_path) as client:
        low_r = client.post("/api/reports", json={"text": "Streetlight is out", "client_id": "cli-1"}).json()
        # Idempotent retry with same client_id returns same report
        dup_r = client.post("/api/reports", json={"text": "Streetlight is out", "client_id": "cli-1"}).json()
        assert dup_r["id"] == low_r["id"]

        crit_r = client.post("/api/reports", json={"text": "Father is not breathing at Sector 5", "latitude": 28.6, "longitude": 77.2}).json()
        high_r = client.post("/api/reports", json={"text": "Fire in building on 2nd floor"}).json()

        _wait_ai_done(client, low_r["id"])
        crit_done = _wait_ai_done(client, crit_r["id"])
        _wait_ai_done(client, high_r["id"])

        assert crit_done["urgency"] == "critical"
        assert crit_done["red_flags"] == ["not_breathing: not breathing"]

        # Staff listing is sorted critical -> high -> low
        staff_token = client.post("/api/auth/login", json={"username": "coordinator1", "password": "coord123"}).json()["access_token"]
        listed = client.get("/api/reports", headers={"Authorization": f"Bearer {staff_token}"}).json()
        assert [x["urgency"] for x in listed] == ["critical", "high", "low"]


def test_human_override_requires_staff_and_writes_audit(tmp_path: Path):
    with _make_client(tmp_path) as client:
        cit_token = client.post("/api/auth/login", json={"username": "citizen1", "password": "citizen123"}).json()["access_token"]
        resp_token = client.post("/api/auth/login", json={"username": "responder1", "password": "responder123"}).json()["access_token"]

        rep = client.post(
            "/api/reports",
            json={"text": "Fire in kitchen"},
            headers={"Authorization": f"Bearer {cit_token}"},
        ).json()
        _wait_ai_done(client, rep["id"])

        # Citizen cannot override
        forbidden = client.patch(
            f"/api/reports/{rep['id']}/triage",
            json={"urgency": "low"},
            headers={"Authorization": f"Bearer {cit_token}"},
        )
        assert forbidden.status_code == 403

        # Responder can override
        patched = client.patch(
            f"/api/reports/{rep['id']}/triage",
            json={"urgency": "low", "status": "resolved", "override_notes": "Confirmed false alarm on call"},
            headers={"Authorization": f"Bearer {resp_token}"},
        )
        assert patched.status_code == 200
        body = patched.json()
        assert body["urgency"] == "low"
        assert body["status"] == "resolved"
        assert body["human_overridden"] is True

        detail = client.get(
            f"/api/reports/{rep['id']}", headers={"Authorization": f"Bearer {resp_token}"}
        ).json()
        actions = [a["action"] for a in detail["audit"]]
        assert "submitted" in actions and "ai_triaged" in actions and "human_override" in actions


def test_websocket_broadcasts_on_create_and_ai_done(tmp_path: Path):
    with _make_client(tmp_path) as client:
        with client.websocket_connect("/ws/reports") as ws:
            ws.send_json({"token": _auth(client)["Authorization"].split()[1]})
            assert ws.receive_json() == {"event": "ready", "data": {"staff": True}}
            created = client.post("/api/reports", json={"text": "Father not breathing"}).json()
            msg1 = ws.receive_json()
            assert msg1["event"] == "report.created"
            assert msg1["data"]["id"] == created["id"]

            msg2 = ws.receive_json()
            assert msg2["event"] == "report.updated"
            assert msg2["data"]["ai_status"] == "done"
            assert msg2["data"]["urgency"] == "critical"
