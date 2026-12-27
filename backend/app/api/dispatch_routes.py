"""Simulated ambulance, hospital bed availability, route suggestion, and dispatch tracking."""
from __future__ import annotations

import json
import math
import secrets
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from ..auth import require_roles
from ..db import get_connection, public_report, row_to_report_dict, utc_now

router = APIRouter(prefix="/api", tags=["dispatch"])

# Default coordinates if a report has no GPS attached (central demo area)
DEFAULT_INCIDENT_LAT = 28.6139
DEFAULT_INCIDENT_LNG = 77.2090


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def build_route_points(
    amb_lat: float,
    amb_lng: float,
    inc_lat: float,
    inc_lng: float,
    hosp_lat: float,
    hosp_lng: float,
    steps_per_leg: int = 4,
) -> list[list[float]]:
    """Interpolate a smooth multi-step route: ambulance -> incident -> hospital."""
    pts: list[list[float]] = []
    for i in range(steps_per_leg):
        t = i / steps_per_leg
        pts.append([round(amb_lat + (inc_lat - amb_lat) * t, 6), round(amb_lng + (inc_lng - amb_lng) * t, 6)])
    for i in range(steps_per_leg + 1):
        t = i / steps_per_leg
        pts.append([round(inc_lat + (hosp_lat - inc_lat) * t, 6), round(inc_lng + (hosp_lng - inc_lng) * t, 6)])
    return pts


def _report_coords(report_row) -> tuple[float, float, bool]:
    if report_row["latitude"] is not None and report_row["longitude"] is not None:
        return float(report_row["latitude"]), float(report_row["longitude"]), True
    return DEFAULT_INCIDENT_LAT, DEFAULT_INCIDENT_LNG, False


class BookDispatchRequest(BaseModel):
    report_id: str
    ambulance_id: Optional[str] = None
    hospital_id: Optional[str] = None


@router.get("/resources/hospitals")
def list_hospitals(request: Request):
    conn = get_connection(request.app.state.db_path)
    try:
        rows = conn.execute("SELECT * FROM hospitals ORDER BY available_beds DESC, name ASC").fetchall()
        return {
            "simulated": True,
            "notice": "Simulated hospital bed data for local demonstration only.",
            "hospitals": [dict(r) for r in rows],
        }
    finally:
        conn.close()


@router.get("/resources/ambulances")
def list_ambulances(request: Request):
    conn = get_connection(request.app.state.db_path)
    try:
        rows = conn.execute("SELECT * FROM ambulances ORDER BY id ASC").fetchall()
        return {
            "simulated": True,
            "notice": "Simulated ambulance locations and telemetry for local demonstration only.",
            "ambulances": [dict(r) for r in rows],
        }
    finally:
        conn.close()


@router.get("/dispatch/active")
def list_dispatches(
    request: Request,
    staff: dict = Depends(require_roles("responder", "coordinator")),
):
    conn = get_connection(request.app.state.db_path)
    try:
        rows = conn.execute("SELECT * FROM dispatches ORDER BY created_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["route"] = json.loads(d.pop("route_json") or "[]")
            out.append(d)
        return {"simulated": True, "dispatches": out}
    finally:
        conn.close()


@router.get("/dispatch/suggest")
def suggest_dispatch(
    report_id: str,
    request: Request,
    staff: dict = Depends(require_roles("responder", "coordinator")),
):
    conn = get_connection(request.app.state.db_path)
    try:
        rep = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        if rep is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found")
        inc_lat, inc_lng, has_gps = _report_coords(rep)

        ambs = conn.execute("SELECT * FROM ambulances WHERE status = 'available'").fetchall()
        if not ambs:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No simulated ambulances available")
        nearest_amb = min(ambs, key=lambda a: haversine_km(a["latitude"], a["longitude"], inc_lat, inc_lng))

        hosps = conn.execute("SELECT * FROM hospitals WHERE available_beds > 0").fetchall()
        if not hosps:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No simulated hospitals with available beds")
        nearest_hosp = min(hosps, key=lambda h: haversine_km(inc_lat, inc_lng, h["latitude"], h["longitude"]))

        d1 = haversine_km(nearest_amb["latitude"], nearest_amb["longitude"], inc_lat, inc_lng)
        d2 = haversine_km(inc_lat, inc_lng, nearest_hosp["latitude"], nearest_hosp["longitude"])
        total_km = round(d1 + d2, 2)
        eta_min = max(2, round((total_km / 35.0) * 60))
        route = build_route_points(
            nearest_amb["latitude"],
            nearest_amb["longitude"],
            inc_lat,
            inc_lng,
            nearest_hosp["latitude"],
            nearest_hosp["longitude"],
        )
        return {
            "simulated": True,
            "report_id": report_id,
            "incident_coords": [inc_lat, inc_lng],
            "used_fallback_coords": not has_gps,
            "ambulance": dict(nearest_amb),
            "hospital": dict(nearest_hosp),
            "distance_km": total_km,
            "eta_min": eta_min,
            "route": route,
        }
    finally:
        conn.close()


@router.post("/dispatch/book", status_code=status.HTTP_201_CREATED)
async def book_dispatch(
    body: BookDispatchRequest,
    request: Request,
    staff: dict = Depends(require_roles("responder", "coordinator")),
):
    conn = get_connection(request.app.state.db_path)
    try:
        rep = conn.execute("SELECT * FROM reports WHERE id = ?", (body.report_id,)).fetchone()
        if rep is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found")
        inc_lat, inc_lng, _ = _report_coords(rep)

        if body.ambulance_id:
            amb = conn.execute("SELECT * FROM ambulances WHERE id = ?", (body.ambulance_id,)).fetchone()
            if amb is None or amb["status"] != "available":
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Selected ambulance is not available")
        else:
            ambs = conn.execute("SELECT * FROM ambulances WHERE status = 'available'").fetchall()
            if not ambs:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No simulated ambulances available")
            amb = min(ambs, key=lambda a: haversine_km(a["latitude"], a["longitude"], inc_lat, inc_lng))

        if body.hospital_id:
            hosp = conn.execute("SELECT * FROM hospitals WHERE id = ?", (body.hospital_id,)).fetchone()
            if hosp is None or hosp["available_beds"] <= 0:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Selected hospital has no available beds")
        else:
            hosps = conn.execute("SELECT * FROM hospitals WHERE available_beds > 0").fetchall()
            if not hosps:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No simulated hospitals with available beds")
            hosp = min(hosps, key=lambda h: haversine_km(inc_lat, inc_lng, h["latitude"], h["longitude"]))

        d1 = haversine_km(amb["latitude"], amb["longitude"], inc_lat, inc_lng)
        d2 = haversine_km(inc_lat, inc_lng, hosp["latitude"], hosp["longitude"])
        total_km = round(d1 + d2, 2)
        eta_min = max(2, round((total_km / 35.0) * 60))
        route = build_route_points(
            amb["latitude"], amb["longitude"], inc_lat, inc_lng, hosp["latitude"], hosp["longitude"]
        )

        dispatch_id = f"dsp_{secrets.token_hex(5)}"
        now = utc_now()
        conn.execute(
            """
            INSERT INTO dispatches (
                id, report_id, ambulance_id, hospital_id, route_json,
                step_index, distance_km, eta_min, status, created_by, is_simulated, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, 'en_route', ?, 1, ?, ?)
            """,
            (dispatch_id, body.report_id, amb["id"], hosp["id"], json.dumps(route), total_km, eta_min, staff["username"], now, now),
        )
        conn.execute(
            "UPDATE ambulances SET status = 'en_route', assigned_report_id = ?, target_hospital_id = ?, updated_at = ? WHERE id = ?",
            (body.report_id, hosp["id"], now, amb["id"]),
        )
        conn.execute(
            "UPDATE hospitals SET available_beds = MAX(0, available_beds - 1), updated_at = ? WHERE id = ?",
            (now, hosp["id"]),
        )
        conn.execute(
            "UPDATE reports SET status = 'dispatched', updated_at = ? WHERE id = ?",
            (now, body.report_id),
        )
        conn.execute(
            "INSERT INTO triage_audit (report_id, actor_id, actor_role, action, details_json, created_at) VALUES (?, ?, ?, 'ambulance_booked', ?, ?)",
            (
                body.report_id,
                staff["id"],
                staff["role"],
                json.dumps({"dispatch_id": dispatch_id, "ambulance_id": amb["id"], "hospital_id": hosp["id"], "simulated": True}),
                now,
            ),
        )
        conn.commit()
        updated_rep = row_to_report_dict(conn.execute("SELECT * FROM reports WHERE id = ?", (body.report_id,)).fetchone())
        dsp_row = dict(conn.execute("SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)).fetchone())
        dsp_row["route"] = json.loads(dsp_row.pop("route_json") or "[]")
    finally:
        conn.close()

    await request.app.state.ws_manager.broadcast(
        "report.updated", updated_rep, body.report_id, public_report(updated_rep)
    )
    await request.app.state.ws_manager.broadcast("dispatch.updated", dsp_row)
    return {"simulated": True, "dispatch": dsp_row, "report": updated_rep}


@router.post("/dispatch/{dispatch_id}/step")
async def step_simulated_ambulance(
    dispatch_id: str,
    request: Request,
    staff: dict = Depends(require_roles("responder", "coordinator")),
):
    conn = get_connection(request.app.state.db_path)
    try:
        dsp = conn.execute("SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)).fetchone()
        if dsp is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dispatch not found")

        route = json.loads(dsp["route_json"] or "[]")
        next_idx = min(len(route) - 1, dsp["step_index"] + 1)
        lat, lng = route[next_idx]
        midpoint = len(route) // 2

        if next_idx >= len(route) - 1:
            amb_status, dsp_status = "available", "arrived_hospital"
        elif next_idx >= midpoint:
            amb_status, dsp_status = "transporting", "transporting"
        else:
            amb_status, dsp_status = "en_route", "en_route"

        now = utc_now()
        conn.execute(
            "UPDATE dispatches SET step_index = ?, status = ?, updated_at = ? WHERE id = ?",
            (next_idx, dsp_status, now, dispatch_id),
        )
        if amb_status == "available":
            conn.execute(
                "UPDATE ambulances SET status = 'available', latitude = ?, longitude = ?, assigned_report_id = NULL, target_hospital_id = NULL, updated_at = ? WHERE id = ?",
                (lat, lng, now, dsp["ambulance_id"]),
            )
            conn.execute(
                "UPDATE reports SET status = 'resolved', updated_at = ? WHERE id = ?",
                (now, dsp["report_id"]),
            )
        else:
            conn.execute(
                "UPDATE ambulances SET status = ?, latitude = ?, longitude = ?, updated_at = ? WHERE id = ?",
                (amb_status, lat, lng, now, dsp["ambulance_id"]),
            )
        conn.commit()
        updated_amb = dict(conn.execute("SELECT * FROM ambulances WHERE id = ?", (dsp["ambulance_id"],)).fetchone())
        updated_dsp = dict(conn.execute("SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)).fetchone())
        updated_dsp["route"] = json.loads(updated_dsp.pop("route_json") or "[]")
    finally:
        conn.close()

    await request.app.state.ws_manager.broadcast("dispatch.updated", updated_dsp)
    return {"simulated": True, "ambulance": updated_amb, "dispatch": updated_dsp}
