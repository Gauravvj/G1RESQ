"""Tests for simulated hospitals, ambulances, route suggestion, and dispatch tracking."""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.main import create_app
from backend.tests.test_api import _fake_assessor, _wait_ai_done


def test_simulated_resources_are_labeled(tmp_path: Path):
    app = create_app(db_path=tmp_path / "disp.db", assessor_fn=_fake_assessor)
    with TestClient(app) as client:
        h = client.get("/api/resources/hospitals").json()
        a = client.get("/api/resources/ambulances").json()
        assert h["simulated"] is True and len(h["hospitals"]) >= 3
        assert all(row["is_simulated"] == 1 and "SIMULATED" in row["name"] for row in h["hospitals"])
        assert a["simulated"] is True and len(a["ambulances"]) >= 3
        assert all(row["is_simulated"] == 1 and "SIM" in row["callsign"] for row in a["ambulances"])


def test_suggest_book_and_step_dispatch(tmp_path: Path):
    app = create_app(db_path=tmp_path / "disp2.db", assessor_fn=_fake_assessor)
    with TestClient(app) as client:
        cit_token = client.post("/api/auth/login", json={"username": "citizen1", "password": "citizen123"}).json()["access_token"]
        staff_token = client.post("/api/auth/login", json={"username": "responder1", "password": "responder123"}).json()["access_token"]

        rep = client.post(
            "/api/reports",
            json={"text": "Father not breathing", "latitude": 28.62, "longitude": 77.21},
            headers={"Authorization": f"Bearer {cit_token}"},
        ).json()
        _wait_ai_done(client, rep["id"])

        # Citizen cannot book
        assert client.post(
            "/api/dispatch/book",
            json={"report_id": rep["id"]},
            headers={"Authorization": f"Bearer {cit_token}"},
        ).status_code == 403

        # Staff can suggest route
        sug = client.get(
            f"/api/dispatch/suggest?report_id={rep['id']}",
            headers={"Authorization": f"Bearer {staff_token}"},
        )
        assert sug.status_code == 200
        s_data = sug.json()
        assert s_data["simulated"] is True
        assert len(s_data["route"]) >= 5

        # Staff books ambulance
        booked = client.post(
            "/api/dispatch/book",
            json={"report_id": rep["id"]},
            headers={"Authorization": f"Bearer {staff_token}"},
        )
        assert booked.status_code == 201
        b_data = booked.json()
        assert b_data["report"]["status"] == "dispatched"
        dsp_id = b_data["dispatch"]["id"]

        # Step ambulance tracking
        stepped = client.post(
            f"/api/dispatch/{dsp_id}/step",
            headers={"Authorization": f"Bearer {staff_token}"},
        )
        assert stepped.status_code == 200
        assert stepped.json()["dispatch"]["step_index"] == 1
