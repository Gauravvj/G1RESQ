"""Backend configuration settings (environment variables override the defaults)."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class BackendSettings:
    db_path: Path = Path(os.environ.get("G1RESQ_DB_PATH", str(BACKEND_DIR / "g1resq.db")))
    secret_key: str = os.environ.get("G1RESQ_SECRET_KEY", "")
    token_ttl_sec: int = int(os.environ.get("G1RESQ_TOKEN_TTL_SEC", "86400"))
    # How often failed AI assessments are tried again (Ollama may have been down).
    ai_retry_sec: float = float(os.environ.get("G1RESQ_AI_RETRY_SEC", "30"))
    # Simulated ambulances move by themselves every few seconds (0 = only by button).
    sim_tick_sec: float = float(os.environ.get("G1RESQ_SIM_TICK_SEC", "5"))
    # Demo logins have public passwords. Set to 0 before any real use.
    demo_users: bool = os.environ.get("G1RESQ_DEMO_USERS", "1") != "0"
    frontend_dist: Path = Path(
        os.environ.get("G1RESQ_FRONTEND_DIST", str(BACKEND_DIR.parent / "frontend" / "dist"))
    )


def resolve_secret_key(settings: BackendSettings, db_path: Path) -> str:
    """Use G1RESQ_SECRET_KEY, or create a random key once and keep it beside the database.

    A key written in the source code would let anyone forge a staff login.
    """
    if settings.secret_key:
        return settings.secret_key
    key_file = db_path.parent / "g1resq_secret.key"   # *.key is git-ignored
    if key_file.exists():
        key = key_file.read_text(encoding="ascii").strip()
        if key:
            return key
    db_path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_hex(32)
    key_file.write_text(key, encoding="ascii")
    return key
