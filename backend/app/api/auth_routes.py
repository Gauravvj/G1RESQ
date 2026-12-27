"""Authentication routes: register, login, current user."""
from __future__ import annotations

import secrets
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from ..auth import create_token, get_current_user, get_optional_user
from ..db import get_connection, hash_password, utc_now, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=50)
    password: str = Field(min_length=6, max_length=128)
    full_name: str = Field(default="", max_length=100)
    role: Literal["citizen", "responder", "coordinator"] = "citizen"


class LoginRequest(BaseModel):
    username: str
    password: str


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(
    body: RegisterRequest,
    request: Request,
    creator: Optional[dict] = Depends(get_optional_user),
):
    """Anyone can register as a citizen. Only a coordinator can create staff accounts."""
    if body.role != "citizen" and (creator is None or creator["role"] != "coordinator"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a coordinator can create staff accounts",
        )
    conn = get_connection(request.app.state.db_path)
    try:
        existing = conn.execute(
            "SELECT id FROM users WHERE username = ?", (body.username.strip(),)
        ).fetchone()
        if existing:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already exists")

        user_id = f"usr_{secrets.token_hex(6)}"
        now = utc_now()
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, full_name, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                user_id,
                body.username.strip(),
                hash_password(body.password),
                body.role,
                body.full_name.strip(),
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    settings = request.app.state.settings
    token = create_token(user_id, body.username.strip(), body.role, request.app.state.secret_key, settings.token_ttl_sec)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user_id,
            "username": body.username.strip(),
            "role": body.role,
            "full_name": body.full_name.strip(),
        },
    }


@router.post("/login")
def login(body: LoginRequest, request: Request):
    conn = get_connection(request.app.state.db_path)
    try:
        row = conn.execute(
            "SELECT id, username, password_hash, role, full_name FROM users WHERE username = ?",
            (body.username.strip(),),
        ).fetchone()
    finally:
        conn.close()

    if row is None or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    settings = request.app.state.settings
    token = create_token(row["id"], row["username"], row["role"], request.app.state.secret_key, settings.token_ttl_sec)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": row["id"],
            "username": row["username"],
            "role": row["role"],
            "full_name": row["full_name"],
        },
    }


@router.get("/me")
def me(user: dict = Depends(get_current_user)):
    return user
