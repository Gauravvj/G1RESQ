"""Backend configuration settings."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class BackendSettings:
    db_path: Path = Path(os.environ.get("G1RESQ_DB_PATH", str(BACKEND_DIR / "g1resq.db")))
    secret_key: str = os.environ.get("G1RESQ_SECRET_KEY", "g1resq-local-offline-dev-secret")
    token_ttl_sec: int = int(os.environ.get("G1RESQ_TOKEN_TTL_SEC", "86400"))
