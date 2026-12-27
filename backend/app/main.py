"""FastAPI entry point for G1RESQ backend."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from .api.auth_routes import router as auth_router
from .api.dispatch_routes import router as dispatch_router
from .api.media_routes import router as media_router
from .api.report_routes import router as report_router
from .config import BackendSettings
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
    ai_worker = AIQueueWorker(resolved_db, ws_manager, assessor_fn=assessor_fn)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(resolved_db)
        ai_worker.start()
        try:
            yield
        finally:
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
        allow_origins=["*"],
        allow_credentials=True,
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
        await ws_manager.connect(ws)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            ws_manager.disconnect(ws)

    return app


app = create_app()
