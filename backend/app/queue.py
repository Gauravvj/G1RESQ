"""Single-worker background AI triage queue.

Runs one report at a time through g1resq_ai.pipeline.assess_report(text)
so local Gemma 3n E2B stays within the 8 GB RAM budget.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Optional

from g1resq_ai.pipeline import assess_report

from .db import get_connection, row_to_report_dict, utc_now
from .ws import ConnectionManager


class AIQueueWorker:
    def __init__(
        self,
        db_path: Path,
        ws_manager: ConnectionManager,
        assessor_fn: Optional[Callable[[str], object]] = None,
    ) -> None:
        self.db_path = db_path
        self.ws_manager = ws_manager
        self.assessor_fn = assessor_fn or assess_report
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="g1resq-ai-worker")

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def enqueue(self, report_id: str) -> None:
        await self._queue.put(report_id)

    def pending_count(self) -> int:
        return self._queue.qsize()

    async def _run(self) -> None:
        while True:
            report_id = await self._queue.get()
            try:
                await self._process_one(report_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._mark_failed(report_id, str(exc))
            finally:
                self._queue.task_done()

    def _mark_failed(self, report_id: str, error: str) -> None:
        conn = get_connection(self.db_path)
        try:
            now = utc_now()
            conn.execute(
                "UPDATE reports SET ai_status = 'failed', status = 'triaged', urgency = COALESCE(urgency, 'high'), needs_human_review = 1, updated_at = ? WHERE id = ?",
                (now, report_id),
            )
            conn.execute(
                "INSERT INTO triage_audit (report_id, actor_id, actor_role, action, details_json, created_at) VALUES (?, 'ai_engine', 'system', 'ai_failed', ?, ?)",
                (report_id, json.dumps({"error": error}), now),
            )
            conn.commit()
        finally:
            conn.close()

    async def _process_one(self, report_id: str) -> None:
        conn = get_connection(self.db_path)
        try:
            row = conn.execute("SELECT text FROM reports WHERE id = ?", (report_id,)).fetchone()
            if row is None:
                return
            report_text = row["text"]
            conn.execute(
                "UPDATE reports SET ai_status = 'processing', updated_at = ? WHERE id = ?",
                (utc_now(), report_id),
            )
            conn.commit()
        finally:
            conn.close()

        assessment = await asyncio.to_thread(self.assessor_fn, report_text)

        conn = get_connection(self.db_path)
        try:
            now = utc_now()
            # Do not overwrite urgency/incident_type if a human already overrode it
            existing = conn.execute(
                "SELECT human_overridden FROM reports WHERE id = ?", (report_id,)
            ).fetchone()
            already_overridden = bool(existing and existing["human_overridden"])

            if already_overridden:
                conn.execute(
                    """
                    UPDATE reports SET
                        ai_status = 'done',
                        ai_urgency = ?,
                        rule_floor = ?,
                        people_affected = COALESCE(people_affected, ?),
                        injuries = COALESCE(injuries, ?),
                        extracted_location = COALESCE(extracted_location, ?),
                        summary = COALESCE(summary, ?),
                        evidence_json = ?,
                        red_flags_json = ?,
                        gate_flags_json = ?,
                        missing_info_json = ?,
                        ai_latency_sec = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        assessment.urgency,
                        assessment.rule_urgency_floor,
                        assessment.people_affected,
                        assessment.injuries,
                        assessment.location,
                        assessment.summary,
                        json.dumps(assessment.evidence, ensure_ascii=False),
                        json.dumps(assessment.red_flags, ensure_ascii=False),
                        json.dumps(getattr(assessment, "gate_flags", []), ensure_ascii=False),
                        json.dumps(assessment.missing_info, ensure_ascii=False),
                        assessment.latency_sec,
                        now,
                        report_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE reports SET
                        status = 'triaged',
                        ai_status = 'done',
                        urgency = ?,
                        ai_urgency = ?,
                        rule_floor = ?,
                        incident_type = ?,
                        people_affected = ?,
                        injuries = ?,
                        extracted_location = ?,
                        summary = ?,
                        evidence_json = ?,
                        red_flags_json = ?,
                        gate_flags_json = ?,
                        missing_info_json = ?,
                        needs_human_review = ?,
                        ai_latency_sec = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        assessment.urgency,
                        assessment.llm_urgency or assessment.urgency,
                        assessment.rule_urgency_floor,
                        assessment.incident_type,
                        assessment.people_affected,
                        assessment.injuries,
                        assessment.location,
                        assessment.summary,
                        json.dumps(assessment.evidence, ensure_ascii=False),
                        json.dumps(assessment.red_flags, ensure_ascii=False),
                        json.dumps(getattr(assessment, "gate_flags", []), ensure_ascii=False),
                        json.dumps(assessment.missing_info, ensure_ascii=False),
                        1 if assessment.needs_human_review else 0,
                        assessment.latency_sec,
                        now,
                        report_id,
                    ),
                )

            conn.execute(
                "INSERT INTO triage_audit (report_id, actor_id, actor_role, action, details_json, created_at) VALUES (?, 'ai_engine', 'system', 'ai_triaged', ?, ?)",
                (
                    report_id,
                    json.dumps(
                        {
                            "urgency": assessment.urgency,
                            "incident_type": assessment.incident_type,
                            "rule_floor": assessment.rule_urgency_floor,
                            "fallback_used": assessment.fallback_used,
                        }
                    ),
                    now,
                ),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
            payload = row_to_report_dict(updated) if updated else None
        finally:
            conn.close()

        if payload:
            await self.ws_manager.broadcast("report.updated", payload)
