"""FastAPI entry point for G1RESQ backend."""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .api.auth_routes import router as auth_router
from .api.dispatch_routes import router as dispatch_router, simulate_ambulances
from .api.media_routes import router as media_router
from .api.report_routes import router as report_router
from .auth import is_staff, user_from_token
from .config import BackendSettings, resolve_secret_key
from .db import init_db
from .media import analyze_photo_local, transcribe_audio_local
from .queue import AIQueueWorker
from .ws import ConnectionManager


def create_app(
    db_path: Optional[Path] = None,
    assessor_fn: Optional[Callable[[str], object]] = None,
    transcribe_fn: Optional[Callable[[Path], dict]] = None,
    vision_fn: Optional[Callable[[Path], str]] = None,
) -> FastAPI:
    settings = BackendSettings()
    resolved_db = db_path or settings.db_path
    ws_manager = ConnectionManager()
    ai_worker = AIQueueWorker(
        resolved_db, ws_manager, assessor_fn=assessor_fn, retry_sec=settings.ai_retry_sec,
        vision_fn=vision_fn or analyze_photo_local,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.secret_key = resolve_secret_key(settings, resolved_db)
        init_db(resolved_db, demo_users=settings.demo_users)
        ai_worker.start()
        simulator = None
        if settings.sim_tick_sec > 0:
            simulator = asyncio.create_task(simulate_ambulances(app, settings.sim_tick_sec))
        try:
            yield
        finally:
            if simulator:
                simulator.cancel()
                await asyncio.gather(simulator, return_exceptions=True)
            await ai_worker.stop()

    app = FastAPI(title="G1RESQ API", version="0.2.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.db_path = resolved_db
    app.state.ws_manager = ws_manager
    app.state.ai_worker = ai_worker
    app.state.transcribe_fn = transcribe_fn or transcribe_audio_local
    app.state.vision_fn = vision_fn or analyze_photo_local

    app.add_middleware(
        CORSMiddleware,
        # Only the Vite dev server runs on another origin.
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(auth_router)
    app.include_router(report_router)
    app.include_router(dispatch_router)
    app.include_router(media_router)

    @app.get("/api/health")
    def health():
        return {
            "status": "ok",
            "queue_pending": ai_worker.pending_count(),
        }

    @app.websocket("/ws/reports")
    async def reports_ws(ws: WebSocket):
        client = await ws_manager.connect(ws)
        try:
            while True:
                try:
                    msg = json.loads(await ws.receive_text())
                    watch, token = msg.get("watch") or [], msg.get("token") or ""
                    client.watch = {str(i) for i in watch[:50]}
                    client.staff = is_staff(user_from_token(app, token)) if token else False
                except (ValueError, AttributeError, TypeError, HTTPException):
                    client.staff = False
                await ws.send_json({"event": "ready", "data": {"staff": client.staff}})
        except WebSocketDisconnect:
            pass
        finally:
            ws_manager.disconnect(client)

    # Serve the built website from the same address (after `npm run build`).
    if (settings.frontend_dist / "index.html").exists():
        app.mount("/", StaticFiles(directory=settings.frontend_dist, html=True), name="web")

    return app


app = create_app()
