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


def _setup(client, **report):
    headers = {"Authorization": "Bearer " + client.post(
        "/api/auth/login", json={"username": "responder1", "password": "responder123"}).json()["access_token"]}
    rep = client.post("/api/reports", json={"text": "Father not breathing", **report}).json()
    _wait_ai_done(client, rep["id"])
    return headers, rep["id"]


def _book(client, headers, rid, **extra):
    return client.post("/api/dispatch/book", json={"report_id": rid, **extra}, headers=headers)


def test_no_location_means_no_booking_until_staff_set_it(tmp_path: Path):
    with TestClient(create_app(db_path=tmp_path / "a.db", assessor_fn=_fake_assessor)) as c:
        h, rid = _setup(c)
        assert _book(c, h, rid).status_code == 422
        assert c.get(f"/api/dispatch/suggest?report_id={rid}", headers=h).status_code == 422
        assert c.patch(f"/api/reports/{rid}/triage", json={"latitude": 28.63}, headers=h).status_code == 422
        r = c.patch(f"/api/reports/{rid}/triage", json={"latitude": 28.63, "longitude": 77.22}, headers=h)
        assert r.status_code == 200 and r.json()["human_overridden"] is False
        assert _book(c, h, rid).status_code == 201


def test_double_booking_and_finished_trips_are_rejected(tmp_path: Path):
    with TestClient(create_app(db_path=tmp_path / "b.db", assessor_fn=_fake_assessor)) as c:
        h, rid = _setup(c, latitude=28.63, longitude=77.22)
        d = _book(c, h, rid).json()["dispatch"]
        assert _book(c, h, rid).status_code == 409
        seen = c.get(f"/api/reports/{rid}").json()["dispatch"]
        assert seen["simulated"] is True and seen["eta_min"] >= 1

        done = c.post(f"/api/dispatch/{d['id']}/step?steps=9999", headers=h).json()
        assert done["dispatch"]["status"] == "arrived_hospital" and done["ambulance"]["status"] == "available"
        assert c.get(f"/api/reports/{rid}").json()["status"] == "dispatched"   # only staff close reports

        # The same ambulance is booked again; the old trip must not move or free it
        _, rid2 = _setup(c, latitude=28.60, longitude=77.24)
        assert _book(c, h, rid2, ambulance_id=d["ambulance_id"]).status_code == 201
        assert c.post(f"/api/dispatch/{d['id']}/step", headers=h).status_code == 409
        amb = next(a for a in c.get("/api/resources/ambulances").json()["ambulances"] if a["id"] == d["ambulance_id"])
        assert amb["status"] == "en_route" and amb["assigned_report_id"] == rid2

        c.patch(f"/api/reports/{rid}/triage", json={"status": "resolved"}, headers=h)
        assert _book(c, h, rid).status_code == 409


def test_simulated_ambulance_moves_by_itself(tmp_path: Path, monkeypatch):
    import dataclasses
    import time

    import backend.app.main as main
    fast = dataclasses.replace(main.BackendSettings(), sim_tick_sec=0.02)
    monkeypatch.setattr(main, "BackendSettings", lambda: fast)
    with TestClient(create_app(db_path=tmp_path / "c.db", assessor_fn=_fake_assessor)) as c:
        h, rid = _setup(c, latitude=28.63, longitude=77.22)
        _book(c, h, rid)
        deadline = time.time() + 10
        while time.time() < deadline and c.get(f"/api/reports/{rid}").json()["dispatch"]["status"] != "arrived_hospital":
            time.sleep(0.05)
        assert c.get(f"/api/reports/{rid}").json()["dispatch"]["status"] == "arrived_hospital"


def test_routes_follow_real_roads_and_say_when_they_do_not():
    from backend.app.routing import haversine_km, load_graph, plan_trip

    trip = plan_trip((28.6195, 77.2090), (28.6300, 77.2200), (28.5921, 77.2375))
    assert trip["route_type"] == "road" and len(trip["route"]) > 30
    direct = haversine_km(28.6195, 77.2090, 28.63, 77.22) + haversine_km(28.63, 77.22, 28.5921, 77.2375)
    assert direct < trip["distance_km"] < direct * 2.5
    # Every point between the ends lies on the road network
    on_road = {(f[i], f[i + 1]) for *_, f in load_graph().edges for i in range(0, len(f), 2)}
    inner = [p for p in trip["route"] if p not in ([28.6195, 77.2090], [28.63, 77.22], [28.5921, 77.2375])]
    assert all(tuple(p) in on_road for p in inner)

    outside = plan_trip((19.07, 72.87), (19.08, 72.88), (19.10, 72.90))
    assert outside["route_type"] == "straight_line"


def test_one_way_roads_are_respected():
    from backend.app.routing import RoadGraph

    nodes = [[0.0, 0.0], [0.0, 0.01], [0.01, 0.0]]
    flat = lambda a, b: [*nodes[a], *nodes[b]]
    graph = RoadGraph({"nodes": nodes, "edges": [
        [0, 1, 2, 1, flat(0, 1)], [1, 2, 2, 1, flat(1, 2)], [2, 0, 2, 1, flat(2, 0)]]})
    assert graph.shortest(0, 1)[0] == [nodes[0], nodes[1]]
    assert graph.shortest(1, 0)[0] == [nodes[1], nodes[2], nodes[0]]   # must go around
