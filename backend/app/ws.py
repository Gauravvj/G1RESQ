"""Live updates over WebSocket.

After connecting, a client sends one JSON message (and again when it changes):
    {"token": "<staff token or empty>", "watch": ["rep_...", ...]}
Staff receive every event. Everyone else receives only the public view of the
reports whose IDs they are watching.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional

from fastapi import WebSocket


@dataclass(eq=False)
class Client:
    ws: WebSocket
    staff: bool = False
    watch: set[str] = field(default_factory=set)


class ConnectionManager:
    def __init__(self) -> None:
        self.clients: list[Client] = []

    async def connect(self, ws: WebSocket) -> Client:
        await ws.accept()
        client = Client(ws)
        self.clients.append(client)
        return client

    def disconnect(self, client: Client) -> None:
        if client in self.clients:
            self.clients.remove(client)

    async def broadcast(
        self, event: str, data: Any, report_id: Optional[str] = None, public: Any = None
    ) -> None:
        """Send `data` to staff, and `public` to clients watching `report_id`."""
        for client in list(self.clients):
            if client.staff:
                payload = data
            elif public is not None and report_id in client.watch:
                payload = public
            else:
                continue
            try:
                await client.ws.send_text(json.dumps({"event": event, "data": payload}, ensure_ascii=False))
            except Exception:
                self.disconnect(client)   # the browser is gone; it reconnects by itself
