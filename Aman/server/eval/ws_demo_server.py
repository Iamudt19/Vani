"""Standalone FastAPI WebSocket server for live /web/dashboard testing and demos.

Runs inside Aman's /server/eval scope so the dashboard can run over real WebSockets
(`ws://localhost:8000/ws/dashboard`) with zero external keys or teammate servers.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from server.safety import HandoffStore, mask_dict
from server.eval.stubs.agent_stub import HeadlessReceptionStateMachine
from server.eval.stubs.voice_stub import VoiceProactiveStub

app = FastAPI(title="Cassette PS-01 Aman Live Dashboard WS Bridge")


class EventHub:
    """Broadcasts sequenced WebSocket events to all connected dashboard clients."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._seq_by_session: dict[str, int] = {}

    def next_seq(self, session_id: str) -> int:
        seq = self._seq_by_session.get(session_id, 0) + 1
        self._seq_by_session[session_id] = seq
        return seq

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def broadcast(self, event: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        payload = json.dumps(event, ensure_ascii=False, default=str)
        for client in list(self._clients):
            try:
                await client.send_text(payload)
            except Exception:
                dead.append(client)
        for client in dead:
            self.disconnect(client)

    async def emit(self, event_type: str, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        evt = {
            "type": event_type,
            "session_id": session_id,
            "ts": datetime.now(timezone.utc).isoformat(),
            "seq": self.next_seq(session_id),
            "payload": mask_dict(payload),
        }
        await self.broadcast(evt)
        return evt


hub = EventHub()
voice_stub = VoiceProactiveStub()
sm = HeadlessReceptionStateMachine(voice_stub=voice_stub)
handoff_store = HandoffStore(event_sink=hub.broadcast)


class TurnRequest(BaseModel):
    session_id: str = "call_live_01"
    text: str
    lang: str = "en"


@app.post("/demo/turn")
async def run_demo_turn(req: TurnRequest) -> dict[str, Any]:
    """Drive a live turn through safety + knowledge + headless state machine and stream WS events."""
    await hub.emit("transcript", req.session_id, {"role": "caller", "text": req.text, "partial": False})
    chunks: list[str] = []
    async for chunk in sm.handle_turn(req.session_id, req.text, req.lang):
        if chunk.text:
            chunks.append(chunk.text)

    ctx = sm.sessions[req.session_id]
    reply = chunks[-1] if chunks else ""
    await hub.emit("transcript", req.session_id, {"role": "agent", "text": reply, "partial": False})
    await hub.emit(
        "state_change",
        req.session_id,
        {"from": "active", "to": ctx.state, "reason": ctx.last_outcome, "collected_fields": ctx.collected_fields},
    )
    if ctx.handoff_packets:
        await handoff_store.record_and_push(ctx.handoff_packets[-1])
    if ctx.last_outcome == "hold_created":
        expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        await hub.emit(
            "hold_update",
            req.session_id,
            {
                "hold_id": "hold_live_101",
                "resource_type": ctx.collected_fields.get("resource_type", "appointment"),
                "expires_at": expires,
                "status": "held",
            },
        )
    return {"session_id": req.session_id, "state": ctx.state, "reply": reply}


@app.websocket("/ws/dashboard")
async def dashboard_ws(ws: WebSocket) -> None:
    """Live WebSocket endpoint consumed by /web/dashboard."""
    await hub.connect(ws)
    try:
        while True:
            raw = await ws.receive_text()
            msg = json.loads(raw)
            action = msg.get("action")
            session_id = msg.get("session_id", "call_live_01")
            if action == "simulate_payment_success":
                await hub.emit("payment_event", session_id, {"status": "paid"})
                await hub.emit(
                    "audit",
                    session_id,
                    {
                        "actor": "payment_webhook",
                        "action": "simulate_payment_success",
                        "detail_masked": f"Webhook confirmed payment for {session_id}",
                    },
                )
            elif action == "staff_bed_override":
                hold_id = msg.get("hold_id", "hold_live_101")
                await hub.emit(
                    "audit",
                    session_id,
                    {
                        "actor": "bed_coordinator_staff",
                        "action": "confirmed_bed_override",
                        "detail_masked": f"Staff override applied to {hold_id}",
                    },
                )
    except WebSocketDisconnect:
        hub.disconnect(ws)
    except asyncio.CancelledError:
        hub.disconnect(ws)
