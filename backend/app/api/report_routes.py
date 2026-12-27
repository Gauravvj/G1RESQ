"""Emergency report routes: submit, list (urgency-sorted), track, human override."""
from __future__ import annotations

import json
import secrets
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from g1resq_ai.safety.rules import check_safety

from ..auth import get_current_user, get_optional_user, is_staff, require_roles
from ..db import attachments_for, dispatch_for, get_connection, public_report, row_to_report_dict, utc_now

router = APIRouter(prefix="/api/reports", tags=["reports"])

URGENCY_SQL_ORDER = """
CASE urgency
    WHEN 'critical' THEN 0
    WHEN 'high' THEN 1
    WHEN 'medium' THEN 3
    WHEN 'low' THEN 4
    ELSE 2  -- not assessed yet: could be serious, so never at the bottom
END
"""


class CreateReportRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)
    location_text: Optional[str] = Field(default=None, max_length=250)
    reporter_name: Optional[str] = Field(default=None, max_length=100)
    client_id: Optional[str] = Field(default=None, max_length=100)
    attachment_ids: list[str] = Field(default_factory=list, max_length=5)


class TriageOverrideRequest(BaseModel):
    urgency: Optional[Literal["critical", "high", "medium", "low"]] = None
    incident_type: Optional[Literal["fire", "flood", "earthquake", "accident", "medical", "other"]] = None
    status: Optional[Literal["triaged", "in_progress", "dispatched", "resolved"]] = None
    override_notes: Optional[str] = Field(default=None, max_length=500)
    needs_human_review: Optional[bool] = None
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)


def _link_attachments(conn, report_id: str, attachment_ids: list[str]) -> None:
    for att_id in attachment_ids:
        conn.execute(
            "UPDATE attachments SET report_id = ? WHERE id = ? AND report_id IS NULL",
            (report_id, att_id),
        )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_report(
    body: CreateReportRequest,
    request: Request,
    user: Optional[dict] = Depends(get_optional_user),
):
    text = " ".join(body.text.split())
    if not text:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Report text is empty")

    conn = get_connection(request.app.state.db_path)
    try:
        # Idempotent offline sync support via client_id
        if body.client_id:
            existing = conn.execute(
                "SELECT * FROM reports WHERE client_id = ?", (body.client_id,)
            ).fetchone()
            if existing is not None:
                _link_attachments(conn, existing["id"], body.attachment_ids)
                conn.commit()
                return {
                    **public_report(row_to_report_dict(existing)),
                    "attachments": attachments_for(conn, existing["id"]),
                }

        report_id = f"rep_{secrets.token_hex(6)}"
        now = utc_now()
        # Safety rules are instant: staff see red flags before the model answers.
        safety = check_safety(text)
        reporter_id = user["id"] if user else None
        reporter_name = (
            (body.reporter_name or "").strip()
            or (user["full_name"] or user["username"] if user else "Anonymous")
        )
        conn.execute(
            """
            INSERT INTO reports (
                id, client_id, reporter_id, reporter_name, text,
                latitude, longitude, location_text, status, ai_status,
                urgency, rule_floor, red_flags_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending_ai', 'queued', ?, ?, ?, ?, ?)
            """,
            (
                report_id,
                body.client_id,
                reporter_id,
                reporter_name,
                text,
                body.latitude,
                body.longitude,
                (body.location_text or "").strip() or None,
                safety.floor,
                safety.floor,
                json.dumps(safety.red_flags, ensure_ascii=False),
                now,
                now,
            ),
        )
        conn.execute(
            "INSERT INTO triage_audit (report_id, actor_id, actor_role, action, details_json, created_at) VALUES (?, ?, ?, 'submitted', ?, ?)",
            (
                report_id,
                reporter_id or "anonymous",
                user["role"] if user else "citizen",
                json.dumps({"client_id": body.client_id, "attachments": len(body.attachment_ids)}),
                now,
            ),
        )
        _link_attachments(conn, report_id, body.attachment_ids)
        conn.commit()
        row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        payload = {**row_to_report_dict(row), "attachments": attachments_for(conn, report_id)}
    finally:
        conn.close()

    request.app.state.ai_worker.enqueue(report_id, safety.floor)
    await request.app.state.ws_manager.broadcast("report.created", payload)
    return {**public_report(payload), "attachments": payload["attachments"]}


@router.get("")
def list_reports(
    request: Request,
    status_filter: Optional[str] = None,
    urgency_filter: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    conn = get_connection(request.app.state.db_path)
    try:
        clauses: list[str] = []
        params: list = []

        # Staff see everything, citizens only their own reports
        if not is_staff(user):
            clauses.append("reporter_id = ?")
            params.append(user["id"])

        if status_filter:
            clauses.append("status = ?")
            params.append(status_filter)
        if urgency_filter:
            clauses.append("urgency = ?")
            params.append(urgency_filter)

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        query = f"SELECT * FROM reports {where} ORDER BY {URGENCY_SQL_ORDER}, created_at DESC"
        rows = conn.execute(query, params).fetchall()
        reports = [row_to_report_dict(r) for r in rows]
        return reports if is_staff(user) else [public_report(r) for r in reports]
    finally:
        conn.close()


@router.get("/{report_id}")
def get_report(
    report_id: str,
    request: Request,
    user: Optional[dict] = Depends(get_optional_user),
):
    """Staff get everything. Anyone else who has the ID can follow its status only."""
    conn = get_connection(request.app.state.db_path)
    try:
        row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found")
        audit_rows = conn.execute(
            "SELECT actor_id, actor_role, action, details_json, created_at FROM triage_audit WHERE report_id = ? ORDER BY id ASC",
            (report_id,),
        ).fetchall()
        extra = {"attachments": attachments_for(conn, report_id), "dispatch": dispatch_for(conn, report_id)}
        if not is_staff(user):
            return {**public_report(row_to_report_dict(row)), **extra}
        data = {**row_to_report_dict(row), **extra}
        data["audit"] = [
            {
                "actor_id": a["actor_id"],
                "actor_role": a["actor_role"],
                "action": a["action"],
                "details": json.loads(a["details_json"] or "{}"),
                "created_at": a["created_at"],
            }
            for a in audit_rows
        ]
        return data
    finally:
        conn.close()


@router.patch("/{report_id}/triage")
async def override_triage(
    report_id: str,
    body: TriageOverrideRequest,
    request: Request,
    staff: dict = Depends(require_roles("responder", "coordinator")),
):
    conn = get_connection(request.app.state.db_path)
    try:
        row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found")

        changes = body.model_dump(exclude_none=True)
        if ("latitude" in changes) != ("longitude" in changes):
            raise HTTPException(status_code=422, detail="Latitude and longitude must be set together")
        if not changes:
            raise HTTPException(status_code=422, detail="Nothing to change")

        now = utc_now()
        # Remember what a human decided, so the AI never overwrites it. Adding a
        # note or moving the status is not an override of the AI's urgency.
        human_fields = set(json.loads(row["human_fields_json"]))
        human_fields |= changes.keys() & {"urgency", "incident_type", "needs_human_review"}
        is_override = bool(changes.keys() & {"urgency", "incident_type"})

        values = {**changes, "human_fields_json": json.dumps(sorted(human_fields)), "updated_at": now}
        if is_override:
            values.update(human_overridden=1, override_by=staff["username"])
        assignments = ", ".join(f"{k} = ?" for k in values)   # keys come from the model above
        conn.execute(f"UPDATE reports SET {assignments} WHERE id = ?", (*values.values(), report_id))
        conn.execute(
            "INSERT INTO triage_audit (report_id, actor_id, actor_role, action, details_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                report_id, staff["id"], staff["role"],
                "human_override" if is_override else "staff_update",
                json.dumps(changes, ensure_ascii=False), now,
            ),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        payload = row_to_report_dict(updated)
    finally:
        conn.close()

    await request.app.state.ws_manager.broadcast(
        "report.updated", payload, report_id, public_report(payload)
    )
    return payload
