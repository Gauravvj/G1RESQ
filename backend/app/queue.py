"""Single-worker background AI triage queue.

Runs one report at a time through g1resq_ai.pipeline.assess_report() so local
Gemma 3n E2B stays within the 8 GB RAM budget. The most urgent reports (by the
instant safety rules) go first. Waiting reports survive a restart, and reports
that failed because the model was unavailable are tried again. Photos are
described afterwards, so a slow photo never delays an urgent text report.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
from pathlib import Path
from typing import Callable, Optional

from g1resq_ai.pipeline import assess_report

from g1resq_ai.schemas import max_urgency

from .db import get_connection, public_report, row_to_report_dict, utc_now
from .ws import ConnectionManager

log = logging.getLogger("g1resq.queue")

_PRIORITY = {"critical": 0, "high": 1}
_PHOTO_PRIORITY = 9
_BACKEND_ERROR = "LLM backend error"
MAX_BAD_ANSWERS = 3   # stop retrying a report the model repeatedly cannot answer


class AIQueueWorker:
    def __init__(
        self,
        db_path: Path,
        ws_manager: ConnectionManager,
        assessor_fn: Optional[Callable[[str], object]] = None,
        retry_sec: float = 30.0,
        vision_fn: Optional[Callable[[Path], str]] = None,
    ) -> None:
        self.vision_fn = vision_fn
        self.db_path = db_path
        self.ws_manager = ws_manager
        self.assessor_fn = assessor_fn
        self.retry_sec = retry_sec
        self._queue: asyncio.PriorityQueue = asyncio.PriorityQueue()
        self._seq = itertools.count()
        self._waiting: set[tuple[str, str]] = set()
        self._tasks: list[asyncio.Task] = []

    def _assess(self, text: str, metadata: dict):
        if self.assessor_fn is not None:
            return self.assessor_fn(text)
        return assess_report(text, metadata=metadata)

    def start(self) -> None:
        if self._tasks:
            return
        self._requeue("ai_status IN ('queued', 'processing')")
        for report_id in self._undescribed_photos():
            self._put("photo", report_id, _PHOTO_PRIORITY)
        self._tasks = [
            asyncio.create_task(self._run(), name="g1resq-ai-worker"),
            asyncio.create_task(self._retry_loop(), name="g1resq-ai-retry"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    def enqueue(self, report_id: str, rule_floor: Optional[str] = None) -> None:
        self._put("report", report_id, _PRIORITY.get(rule_floor, 2))

    def _put(self, kind: str, report_id: str, priority: int) -> None:
        if (kind, report_id) not in self._waiting:
            self._waiting.add((kind, report_id))
            self._queue.put_nowait((priority, next(self._seq), kind, report_id))

    def pending_count(self) -> int:
        return self._queue.qsize()

    def _requeue(self, where: str, limit: int = 1000) -> None:
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                f"SELECT id, rule_floor FROM reports WHERE {where} ORDER BY created_at LIMIT ?", (limit,)
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            self.enqueue(row["id"], row["rule_floor"])

    async def _retry_loop(self) -> None:
        """While the model is down, probe with one report. The rest follow after a success."""
        while True:
            await asyncio.sleep(self.retry_sec)
            if not self._waiting:
                try:
                    self._requeue(f"ai_status = 'failed' AND ai_attempts < {MAX_BAD_ANSWERS}", limit=1)
                except Exception:
                    log.exception("Could not look for failed reports")

    async def _run(self) -> None:
        while True:
            _, _, kind, report_id = await self._queue.get()
            if kind == "photo":
                try:
                    await self._process_photos(report_id)
                except Exception:
                    log.exception("Photo description failed for %s", report_id)
                finally:
                    self._waiting.discard((kind, report_id))
                continue
            try:
                await self._process_one(report_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("AI assessment crashed for %s", report_id)
                try:
                    await self._mark_failed(report_id, str(exc) or type(exc).__name__)
                except Exception:
                    log.exception("Could not record the failure of %s", report_id)
            finally:
                self._waiting.discard((kind, report_id))

    async def _mark_failed(self, report_id: str, error: str) -> None:
        """No AI result: keep the rule floor, treat as at least high, ask for a human."""
        human_wait = not error.startswith(_BACKEND_ERROR)
        conn = get_connection(self.db_path)
        try:
            now = utc_now()
            first = conn.execute("SELECT ai_error FROM reports WHERE id = ?", (report_id,)).fetchone()
            conn.execute(
                """
                UPDATE reports SET
                    ai_status = 'failed',
                    status = CASE WHEN status = 'pending_ai' THEN 'triaged' ELSE status END,
                    urgency = COALESCE(urgency, 'high'),
                    summary = COALESCE(summary, 'Automatic assessment unavailable. Human review required.'),
                    needs_human_review = CASE WHEN human_fields_json LIKE '%needs_human_review%'
                                              THEN needs_human_review ELSE 1 END,
                    ai_error = ?, ai_attempts = ai_attempts + ?, updated_at = ?
                WHERE id = ?
                """,
                (error[:500], 1 if human_wait else 0, now, report_id),
            )
            if first is not None and first["ai_error"] != error[:500]:   # do not repeat it on every retry
                self._audit(conn, report_id, "ai_failed", {"error": error[:500]}, now)
            conn.commit()
        finally:
            conn.close()
        await self._publish(report_id)

    @staticmethod
    def _audit(conn, report_id: str, action: str, details: dict, now: str) -> None:
        conn.execute(
            "INSERT INTO triage_audit (report_id, actor_id, actor_role, action, details_json, created_at) VALUES (?, 'ai_engine', 'system', ?, ?, ?)",
            (report_id, action, json.dumps(details, ensure_ascii=False), now),
        )

    async def _publish(self, report_id: str) -> None:
        conn = get_connection(self.db_path)
        try:
            row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        finally:
            conn.close()
        if row:
            report = row_to_report_dict(row)
            await self.ws_manager.broadcast("report.updated", report, report_id, public_report(report))

    async def _process_one(self, report_id: str) -> None:
        conn = get_connection(self.db_path)
        try:
            row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
            if row is None:
                return
            conn.execute("UPDATE reports SET ai_status = 'processing' WHERE id = ?", (report_id,))
            conn.commit()
        finally:
            conn.close()

        metadata = self._metadata(row)
        assessment = await asyncio.to_thread(self._assess, row["text"], metadata)

        if assessment.fallback_used:
            reason = assessment.notes[0] if assessment.notes else "unknown"
            await self._mark_failed(report_id, reason)
            return

        self._save(report_id, assessment)
        await self._publish(report_id)
        if self._undescribed_photos(report_id):
            self._put("photo", report_id, _PHOTO_PRIORITY)
        # The model works: assess everything that failed while it was down.
        self._requeue(f"ai_status = 'failed' AND ai_attempts < {MAX_BAD_ANSWERS}")

    def _metadata(self, row) -> dict:
        conn = get_connection(self.db_path)
        try:
            captions = conn.execute(
                "SELECT transcript_or_caption FROM attachments WHERE report_id = ? AND media_type = 'image' AND transcript_or_caption != ''",
                (row["id"],),
            ).fetchall()
        finally:
            conn.close()
        return {
            "location_known": row["latitude"] is not None or bool(row["location_text"]),
            "photo_caption": " ".join(c[0] for c in captions),
        }

    def _undescribed_photos(self, report_id: Optional[str] = None) -> list[str]:
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(
                """
                SELECT DISTINCT r.id FROM reports r JOIN attachments a ON a.report_id = r.id
                WHERE a.media_type = 'image' AND a.transcript_or_caption = '' AND r.ai_status = 'done'
                  AND (? IS NULL OR r.id = ?)
                """,
                (report_id, report_id),
            ).fetchall()
        finally:
            conn.close()
        return [r["id"] for r in rows]

    async def _process_photos(self, report_id: str) -> None:
        """Describe new photos, then assess again with them. Urgency can only go up."""
        conn = get_connection(self.db_path)
        try:
            photos = conn.execute(
                "SELECT id, storage_path FROM attachments WHERE report_id = ? AND media_type = 'image' AND transcript_or_caption = ''",
                (report_id,),
            ).fetchall()
        finally:
            conn.close()
        described = False
        for photo in photos:
            caption = (await asyncio.to_thread(self.vision_fn, Path(photo["storage_path"])) or "").strip()
            if not caption:
                continue
            conn = get_connection(self.db_path)
            try:
                conn.execute("UPDATE attachments SET transcript_or_caption = ? WHERE id = ?", (caption, photo["id"]))
                conn.commit()
                row = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
            finally:
                conn.close()
            described = True
        if not described:
            return
        await self._publish(report_id)   # staff see the description straight away
        assessment = await asyncio.to_thread(self._assess, row["text"], self._metadata(row))
        if not assessment.fallback_used:
            assessment.urgency = max_urgency(assessment.urgency, row["urgency"])
            self._save(report_id, assessment)
            await self._publish(report_id)

    def _save(self, report_id: str, a) -> None:
        def dump(value) -> str:
            return json.dumps(value, ensure_ascii=False)

        conn = get_connection(self.db_path)
        try:
            now = utc_now()
            row = conn.execute("SELECT human_fields_json FROM reports WHERE id = ?", (report_id,)).fetchone()
            human_fields = set(json.loads(row["human_fields_json"]))
            values = {
                "ai_status": "done",
                "ai_error": None,
                "ai_urgency": a.llm_urgency,
                "rule_floor": a.rule_urgency_floor,
                "people_affected": a.people_affected,
                "injuries": a.injuries,
                "extracted_location": a.location,
                "summary": a.summary,
                "evidence_json": dump(a.evidence),
                "red_flags_json": dump(a.red_flags),
                "gate_flags_json": dump(a.gate_flags),
                "missing_info_json": dump(a.missing_info),
                "ai_latency_sec": a.latency_sec,
                "updated_at": now,
            }
            # A human decision always wins over the AI, field by field.
            for name, value in (
                ("urgency", a.urgency),
                ("incident_type", a.incident_type),
                ("needs_human_review", 1 if a.needs_human_review else 0),
            ):
                if name not in human_fields:
                    values[name] = value
            assignments = ", ".join(f"{k} = ?" for k in values)
            conn.execute(
                f"UPDATE reports SET {assignments}, "
                "status = CASE WHEN status = 'pending_ai' THEN 'triaged' ELSE status END WHERE id = ?",
                (*values.values(), report_id),
            )
            self._audit(
                conn, report_id, "ai_triaged",
                {"urgency": a.urgency, "model_urgency": a.llm_urgency,
                 "incident_type": a.incident_type, "rule_floor": a.rule_urgency_floor},
                now,
            )
            conn.commit()
        finally:
            conn.close()
