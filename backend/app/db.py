"""SQLite database initialization and helpers."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_password(password: str, salt: Optional[str] = None) -> str:
    salt_hex = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_hex.encode("utf-8"), 100_000)
    return f"{salt_hex}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, expected_hex = stored.split("$", 1)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_hex.encode("utf-8"), 100_000)
    return secrets.compare_digest(dk.hex(), expected_hex)


def get_connection(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


# Columns added after the first release: (table, column, definition)
_ADDED_COLUMNS = [
    ("reports", "ai_error", "TEXT"),
    ("reports", "ai_attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("reports", "human_fields_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("dispatches", "incident_index", "INTEGER NOT NULL DEFAULT 4"),   # old routes had 9 points
    ("dispatches", "eta_incident_min", "INTEGER"),
    ("dispatches", "route_type", "TEXT NOT NULL DEFAULT 'straight_line'"),
]


def _migrate(conn: sqlite3.Connection) -> None:
    """Upgrade an existing database in place, keeping its data."""
    for table, column, definition in _ADDED_COLUMNS:
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column in existing:
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        if column == "human_fields_json":
            conn.execute(
                "UPDATE reports SET human_fields_json = '[\"urgency\", \"incident_type\"]' WHERE human_overridden = 1"
            )
            # Older versions could leave a finished report stuck in 'pending_ai'.
            conn.execute(
                "UPDATE reports SET status = 'triaged' WHERE status = 'pending_ai' AND ai_status IN ('done', 'failed')"
            )


def init_db(db_path: Path, demo_users: bool = True) -> None:
    conn = get_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('citizen', 'responder', 'coordinator')),
                full_name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS reports (
                id TEXT PRIMARY KEY,
                client_id TEXT UNIQUE,
                reporter_id TEXT,
                reporter_name TEXT NOT NULL DEFAULT 'Anonymous',
                text TEXT NOT NULL,
                latitude REAL,
                longitude REAL,
                location_text TEXT,
                status TEXT NOT NULL DEFAULT 'pending_ai',
                ai_status TEXT NOT NULL DEFAULT 'queued',
                urgency TEXT,
                ai_urgency TEXT,
                rule_floor TEXT,
                incident_type TEXT,
                people_affected INTEGER,
                injuries TEXT,
                extracted_location TEXT,
                summary TEXT,
                evidence_json TEXT NOT NULL DEFAULT '[]',
                red_flags_json TEXT NOT NULL DEFAULT '[]',
                gate_flags_json TEXT NOT NULL DEFAULT '[]',
                missing_info_json TEXT NOT NULL DEFAULT '[]',
                needs_human_review INTEGER NOT NULL DEFAULT 1,
                human_overridden INTEGER NOT NULL DEFAULT 0,
                override_by TEXT,
                override_notes TEXT,
                ai_latency_sec REAL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (reporter_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS triage_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                actor_role TEXT NOT NULL,
                action TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                FOREIGN KEY (report_id) REFERENCES reports(id)
            );

            CREATE TABLE IF NOT EXISTS hospitals (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                total_beds INTEGER NOT NULL,
                available_beds INTEGER NOT NULL,
                icu_available INTEGER NOT NULL,
                trauma_level TEXT NOT NULL,
                is_simulated INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ambulances (
                id TEXT PRIMARY KEY,
                callsign TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'available',
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                assigned_report_id TEXT,
                target_hospital_id TEXT,
                is_simulated INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS dispatches (
                id TEXT PRIMARY KEY,
                report_id TEXT NOT NULL,
                ambulance_id TEXT NOT NULL,
                hospital_id TEXT NOT NULL,
                route_json TEXT NOT NULL,
                step_index INTEGER NOT NULL DEFAULT 0,
                distance_km REAL NOT NULL,
                eta_min INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'en_route',
                created_by TEXT NOT NULL,
                is_simulated INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY,
                report_id TEXT,
                media_type TEXT NOT NULL CHECK (media_type IN ('audio', 'image')),
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                storage_path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                transcript_or_caption TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (report_id) REFERENCES reports(id)
            );
            """
        )
        _migrate(conn)
        count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if count == 0 and demo_users:
            now = utc_now()
            demo_rows = [
                ("usr_citizen1", "citizen1", hash_password("citizen123"), "citizen", "Demo Citizen", now),
                ("usr_responder1", "responder1", hash_password("responder123"), "responder", "Demo Responder", now),
                ("usr_coord1", "coordinator1", hash_password("coord123"), "coordinator", "Demo Coordinator", now),
            ]
            conn.executemany(
                "INSERT INTO users (id, username, password_hash, role, full_name, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                demo_rows,
            )

        if conn.execute("SELECT COUNT(*) FROM hospitals").fetchone()[0] == 0:
            now = utc_now()
            sim_hospitals = [
                ("hosp_sim_1", "[SIMULATED] Metro Trauma Center", 28.6289, 77.2185, 120, 18, 4, "Level 1", 1, now),
                ("hosp_sim_2", "[SIMULATED] District General Hospital", 28.5921, 77.2375, 200, 34, 7, "Level 2", 1, now),
                ("hosp_sim_3", "[SIMULATED] Eastside Relief Clinic", 28.6150, 77.2780, 60, 11, 2, "Level 3", 1, now),
                ("hosp_sim_4", "[SIMULATED] North Civil Hospital", 28.6692, 77.2210, 150, 0, 0, "Level 2", 1, now),
            ]
            conn.executemany(
                "INSERT INTO hospitals (id, name, latitude, longitude, total_beds, available_beds, icu_available, trauma_level, is_simulated, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                sim_hospitals,
            )

        if conn.execute("SELECT COUNT(*) FROM ambulances").fetchone()[0] == 0:
            now = utc_now()
            sim_ambulances = [
                ("amb_sim_1", "[SIM] AMB-01 (ALS)", "available", 28.6195, 77.2090, None, None, 1, now),
                ("amb_sim_2", "[SIM] AMB-02 (BLS)", "available", 28.6020, 77.2480, None, None, 1, now),
                ("amb_sim_3", "[SIM] AMB-03 (ALS)", "available", 28.6450, 77.2150, None, None, 1, now),
                ("amb_sim_4", "[SIM] AMB-04 (ICU)", "available", 28.5850, 77.2100, None, None, 1, now),
            ]
            conn.executemany(
                "INSERT INTO ambulances (id, callsign, status, latitude, longitude, assigned_report_id, target_hospital_id, is_simulated, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                sim_ambulances,
            )
        conn.commit()
    finally:
        conn.close()


def row_to_report_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": d["id"],
        "client_id": d["client_id"],
        "reporter_id": d["reporter_id"],
        "reporter_name": d["reporter_name"],
        "text": d["text"],
        "latitude": d["latitude"],
        "longitude": d["longitude"],
        "location_text": d["location_text"],
        "status": d["status"],
        "ai_status": d["ai_status"],
        "urgency": d["urgency"],
        "ai_urgency": d["ai_urgency"],
        "rule_floor": d["rule_floor"],
        "incident_type": d["incident_type"],
        "people_affected": d["people_affected"],
        "injuries": d["injuries"],
        "extracted_location": d["extracted_location"],
        "summary": d["summary"],
        "evidence": json.loads(d["evidence_json"] or "[]"),
        "red_flags": json.loads(d["red_flags_json"] or "[]"),
        "gate_flags": json.loads(d["gate_flags_json"] or "[]"),
        "missing_info": json.loads(d["missing_info_json"] or "[]"),
        "needs_human_review": bool(d["needs_human_review"]),
        "human_overridden": bool(d["human_overridden"]),
        "override_by": d["override_by"],
        "override_notes": d["override_notes"],
        "ai_latency_sec": d["ai_latency_sec"],
        "ai_error": d["ai_error"],
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }


_PUBLIC_FIELDS = (
    "id", "client_id", "text", "latitude", "longitude", "location_text", "status", "ai_status",
    "urgency", "incident_type", "summary", "red_flags", "missing_info",
    "needs_human_review", "human_overridden", "created_at", "updated_at",
)


def public_report(report: dict[str, Any]) -> dict[str, Any]:
    """What someone who only holds the report ID may see: no reporter, notes or audit trail."""
    return {k: report[k] for k in _PUBLIC_FIELDS}


def attachments_for(conn: sqlite3.Connection, report_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, media_type, filename, transcript_or_caption, created_at FROM attachments WHERE report_id = ? ORDER BY created_at ASC",
        (report_id,),
    ).fetchall()
    return [{**dict(r), "url": f"/api/media/{r['id']}"} for r in rows]


def dispatch_for(conn: sqlite3.Connection, report_id: str) -> Optional[dict[str, Any]]:
    """The latest ambulance trip for a report, as shown to the citizen."""
    row = conn.execute(
        """
        SELECT d.*, a.callsign FROM dispatches d JOIN ambulances a ON a.id = d.ambulance_id
        WHERE d.report_id = ? ORDER BY d.created_at DESC LIMIT 1
        """,
        (report_id,),
    ).fetchone()
    if row is None:
        return None
    left = max(0.0, 1 - row["step_index"] / max(1, row["incident_index"]))
    return {
        "ambulance": row["callsign"],
        "status": row["status"],
        "eta_min": round((row["eta_incident_min"] or row["eta_min"]) * left),
        "simulated": bool(row["is_simulated"]),
    }
