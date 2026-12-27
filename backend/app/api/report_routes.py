"""Emergency report routes: submit, list (urgency-sorted), track, human override."""
from __future__ import annotations

import json
import secrets
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from ..auth import get_optional_user, require_roles
from ..db import get_connection, row_to_report_dict, utc_now

router = APIRouter(prefix="/api/reports", tags=["reports"])

URGENCY_SQL_ORDER = """
CASE urgency
    WHEN 'critical' THEN 0
    WHEN 'high' THEN 1
    WHEN 'medium' THEN 2
    WHEN 'low' THEN 3
    ELSE 4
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
    status: Optional[Literal["pending_ai", "triaged", "in_progress", "dispatched", "resolved"]] = None
    override_notes: Optional[str] = Field(default=None, max_length=500)
    needs_human_review: Optional[bool] = None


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
                return row_to_report_dict(existing)

        report_id = f"rep_{secrets.token_hex(6)}"
        now = utc_now()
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
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending_ai', 'queued', ?, ?)
            """,
            (
                report_id,
                body.client_id,
                reporter_id,
                reporter_name,
                text,
                body.latitude,
                body.longitude,
                body.location_text,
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
        attachments = []
        if body.attachment_ids:
            for att_id in body.attachment_ids:
                conn.execute(
                    "UPDATE attachments SET report_id = ? WHERE id = ? AND report_id IS NULL",
                    (report_id, att_id),
                )
            att_rows = conn.execute(
                "SELECT id, media_type, filename, transcript_or_caption, created_at FROM attachments WHERE report_id = ? ORDER BY created_at ASC",
                (report_id,),
            ).fetchall()
            attachments = [
                {
                    "id": a["id"],
                    "media_type": a["media_type"],
                    "filename": a["filename"],
                    "transcript_or_caption": a["transcript_or_caption"],
                    "url": f"/api/media/{a['id']}",
                    "created_at": a["created_at"],
                }
                for a in att_rows
            ]
        conn.commit()
        row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        payload = row_to_report_dict(row)
        payload["attachments"] = attachments
    finally:
        conn.close()

    await request.app.state.ai_worker.enqueue(report_id)
    await request.app.state.ws_manager.broadcast("report.created", payload)
    return payload


@router.get("")
def list_reports(
    request: Request,
    status_filter: Optional[str] = None,
    urgency_filter: Optional[str] = None,
    user: Optional[dict] = Depends(get_optional_user),
):
    conn = get_connection(request.app.state.db_path)
    try:
        clauses: list[str] = []
        params: list = []

        # Citizens see only their own reports if authenticated; staff see all
        if user and user["role"] == "citizen":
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
        return [row_to_report_dict(r) for r in rows]
    finally:
        conn.close()


@router.get("/{report_id}")
def get_report(report_id: str, request: Request):
    conn = get_connection(request.app.state.db_path)
    try:
        row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found")
        audit_rows = conn.execute(
            "SELECT actor_id, actor_role, action, details_json, created_at FROM triage_audit WHERE report_id = ? ORDER BY id ASC",
            (report_id,),
        ).fetchall()
        att_rows = conn.execute(
            "SELECT id, media_type, filename, transcript_or_caption, created_at FROM attachments WHERE report_id = ? ORDER BY created_at ASC",
            (report_id,),
        ).fetchall()
        data = row_to_report_dict(row)
        data["attachments"] = [
            {
                "id": a["id"],
                "media_type": a["media_type"],
                "filename": a["filename"],
                "transcript_or_caption": a["transcript_or_caption"],
                "url": f"/api/media/{a['id']}",
                "created_at": a["created_at"],
            }
            for a in att_rows
        ]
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

        updates: list[str] = ["human_overridden = 1", "override_by = ?", "updated_at = ?"]
        now = utc_now()
        params: list = [staff["username"], now]
        changes: dict = {}

        if body.urgency is not None:
            updates.append("urgency = ?")
            params.append(body.urgency)
            changes["urgency"] = body.urgency
        if body.incident_type is not None:
            updates.append("incident_type = ?")
            params.append(body.incident_type)
            changes["incident_type"] = body.incident_type
        if body.status is not None:
            updates.append("status = ?")
            params.append(body.status)
            changes["status"] = body.status
        if body.override_notes is not None:
            updates.append("override_notes = ?")
            params.append(body.override_notes)
            changes["override_notes"] = body.override_notes
        if body.needs_human_review is not None:
            updates.append("needs_human_review = ?")
            params.append(1 if body.needs_human_review else 0)
            changes["needs_human_review"] = body.needs_human_review

        params.append(report_id)
        conn.execute(f"UPDATE reports SET {', '.join(updates)} WHERE id = ?", params)
        conn.execute(
            "INSERT INTO triage_audit (report_id, actor_id, actor_role, action, details_json, created_at) VALUES (?, ?, ?, 'human_override', ?, ?)",
            (report_id, staff["id"], staff["role"], json.dumps(changes), now),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        payload = row_to_report_dict(updated)
    finally:
        conn.close()

    await request.app.state.ws_manager.broadcast("report.updated", payload)
    return payload
