"""Simulated ambulances and hospitals, offline road routes, and dispatch tracking."""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel

from ..auth import require_roles
from ..db import dispatch_for, get_connection, public_report, row_to_report_dict, utc_now
from ..routing import ROADS_FILE, haversine_km, plan_trip

log = logging.getLogger("g1resq.dispatch")
router = APIRouter(prefix="/api", tags=["dispatch"])

FINISHED = "arrived_hospital"


def _report_coords(report_row) -> tuple[float, float]:
    """Never guess a location: an ambulance sent to a made-up place is worse than an error."""
    if report_row["latitude"] is None or report_row["longitude"] is None:
        raise HTTPException(
            status_code=422,
            detail="This report has no location. Set it on the map before booking.",
        )
    return float(report_row["latitude"]), float(report_row["longitude"])


def _pick_and_plan(conn, rep, ambulance_id: Optional[str] = None, hospital_id: Optional[str] = None):
    """Nearest free ambulance and nearest hospital with a bed, unless staff chose others."""
    lat, lng = _report_coords(rep)

    def nearest(rows):
        return min(rows, key=lambda r: haversine_km(r["latitude"], r["longitude"], lat, lng))

    ambs = conn.execute("SELECT * FROM ambulances WHERE status = 'available'").fetchall()
    hosps = conn.execute("SELECT * FROM hospitals WHERE available_beds > 0").fetchall()
    if ambulance_id:
        ambs = [a for a in ambs if a["id"] == ambulance_id]
    if hospital_id:
        hosps = [h for h in hosps if h["id"] == hospital_id]
    if not ambs:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Selected ambulance is not available" if ambulance_id else "No simulated ambulances available")
    if not hosps:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Selected hospital has no available beds" if hospital_id else "No simulated hospitals with available beds")
    amb, hosp = nearest(ambs), nearest(hosps)
    trip = plan_trip((amb["latitude"], amb["longitude"]), (lat, lng), (hosp["latitude"], hosp["longitude"]))
    return amb, hosp, trip


def _dispatch_dict(row) -> dict:
    d = dict(row)
    d["route"] = json.loads(d.pop("route_json") or "[]")
    return d


async def _publish(app, report: dict, trip: Optional[dict], dispatch: dict) -> None:
    ws = app.state.ws_manager
    await ws.broadcast("report.updated", {**report, "dispatch": trip}, report["id"],
                       {**public_report(report), "dispatch": trip})
    await ws.broadcast("dispatch.updated", dispatch)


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
        rows = conn.execute("SELECT * FROM dispatches ORDER BY created_at DESC LIMIT 100").fetchall()
        return {"simulated": True, "dispatches": [_dispatch_dict(r) for r in rows]}
    finally:
        conn.close()


@router.get("/map/roads")
def map_roads():
    """Main roads of the covered area, drawn when map tiles are unavailable."""
    if not ROADS_FILE.exists():
        raise HTTPException(status_code=404, detail="No offline road data installed")
    return Response(
        ROADS_FILE.read_bytes(), media_type="application/json",
        headers={"Content-Encoding": "gzip", "Cache-Control": "max-age=86400"},
    )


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
        amb, hosp, trip = _pick_and_plan(conn, rep)
        return {
            "simulated": True,
            "report_id": report_id,
            "incident_coords": list(_report_coords(rep)),
            "ambulance": dict(amb),
            "hospital": dict(hosp),
            **trip,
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
        if rep["status"] == "resolved":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This report is already resolved")
        if conn.execute(
            "SELECT 1 FROM dispatches WHERE report_id = ? AND status != ?", (body.report_id, FINISHED)
        ).fetchone():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An ambulance is already on its way to this report")
        amb, hosp, trip = _pick_and_plan(conn, rep, body.ambulance_id, body.hospital_id)

        dispatch_id = f"dsp_{secrets.token_hex(5)}"
        now = utc_now()
        conn.execute(
            """
            INSERT INTO dispatches (
                id, report_id, ambulance_id, hospital_id, route_json, step_index, distance_km, eta_min,
                incident_index, eta_incident_min, route_type,
                status, created_by, is_simulated, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, 'en_route', ?, 1, ?, ?)
            """,
            (
                dispatch_id, body.report_id, amb["id"], hosp["id"], json.dumps(trip["route"]),
                trip["distance_km"], trip["eta_min"], trip["incident_index"], trip["eta_incident_min"],
                trip["route_type"], staff["username"], now, now,
            ),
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
        dsp_row = _dispatch_dict(conn.execute("SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)).fetchone())
        trip_info = dispatch_for(conn, body.report_id)
    finally:
        conn.close()

    await _publish(request.app, updated_rep, trip_info, dsp_row)
    return {"simulated": True, "dispatch": dsp_row, "report": updated_rep}


def _advance(conn, dsp, steps: int) -> dict:
    """Move a simulated ambulance along its route."""
    route = json.loads(dsp["route_json"])
    idx = min(len(route) - 1, dsp["step_index"] + steps)
    lat, lng = route[idx]
    finished = idx == len(route) - 1
    if finished:
        dsp_status = FINISHED
    elif idx >= dsp["incident_index"]:
        dsp_status = "transporting"
    else:
        dsp_status = "en_route"

    now = utc_now()
    conn.execute(
        "UPDATE dispatches SET step_index = ?, status = ?, updated_at = ? WHERE id = ?",
        (idx, dsp_status, now, dsp["id"]),
    )
    if finished:
        conn.execute(
            "UPDATE ambulances SET status = 'available', latitude = ?, longitude = ?, assigned_report_id = NULL, target_hospital_id = NULL, updated_at = ? WHERE id = ?",
            (lat, lng, now, dsp["ambulance_id"]),
        )
        # Reaching the hospital does not close the report: a person decides that.
        conn.execute(
            "INSERT INTO triage_audit (report_id, actor_id, actor_role, action, details_json, created_at) VALUES (?, 'simulator', 'system', 'ambulance_arrived_hospital', ?, ?)",
            (dsp["report_id"], json.dumps({"dispatch_id": dsp["id"], "simulated": True}), now),
        )
    else:
        conn.execute(
            "UPDATE ambulances SET status = ?, latitude = ?, longitude = ?, updated_at = ? WHERE id = ?",
            (dsp_status, lat, lng, now, dsp["ambulance_id"]),
        )
    conn.commit()
    return {
        "ambulance": dict(conn.execute("SELECT * FROM ambulances WHERE id = ?", (dsp["ambulance_id"],)).fetchone()),
        "dispatch": _dispatch_dict(conn.execute("SELECT * FROM dispatches WHERE id = ?", (dsp["id"],)).fetchone()),
        "report": row_to_report_dict(conn.execute("SELECT * FROM reports WHERE id = ?", (dsp["report_id"],)).fetchone()),
        "trip": dispatch_for(conn, dsp["report_id"]),
    }


@router.post("/dispatch/{dispatch_id}/step")
async def step_simulated_ambulance(
    dispatch_id: str,
    request: Request,
    steps: int = Query(default=1, ge=1, le=10_000),
    staff: dict = Depends(require_roles("responder", "coordinator")),
):
    """Skip the simulation ahead by a number of route points."""
    conn = get_connection(request.app.state.db_path)
    try:
        dsp = conn.execute("SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)).fetchone()
        if dsp is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dispatch not found")
        if dsp["status"] == FINISHED:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This trip is already finished")
        moved = _advance(conn, dsp, steps)
    finally:
        conn.close()

    await _publish(request.app, moved["report"], moved["trip"], moved["dispatch"])
    return {"simulated": True, "ambulance": moved["ambulance"], "dispatch": moved["dispatch"]}


async def simulate_ambulances(app, tick_sec: float) -> None:
    """Move every active simulated ambulance. A whole trip takes about 24 ticks."""
    while True:
        await asyncio.sleep(tick_sec)
        try:
            conn = get_connection(app.state.db_path)
            try:
                active = conn.execute("SELECT * FROM dispatches WHERE status != ?", (FINISHED,)).fetchall()
                moves = [_advance(conn, d, max(1, len(json.loads(d["route_json"])) // 24)) for d in active]
            finally:
                conn.close()
            for m in moves:
                await _publish(app, m["report"], m["trip"], m["dispatch"])
        except Exception:
            log.exception("Ambulance simulation step failed")
