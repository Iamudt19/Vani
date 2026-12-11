"""FastAPI WebSocket & HTTP server for /server/voice."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from .audio_cache import AudioCache
from .config import VoiceConfig, VoiceMode
from .metrics import TurnMetricsCollector
from .pipeline import VoiceSession
from .proactive import get_session_registry, say_proactive
from .providers import create_stt_provider, create_tts_provider
from .stubs import (
    StubAgentHandler,
    StubEventBus,
    StubSafetyChecker,
    StubStaffEscalator,
)
from .stubs.types import AgentHandler, EventEnvelope, SafetyChecker, StaffEscalator


class ProactiveRequest(BaseModel):
    session_id: str
    text: str


class ModeRequest(BaseModel):
    mode: VoiceMode


class SMSRequest(BaseModel):
    message: str
    sender: str = "VANI-HOSP"


class VoiceRuntime:
    """Shared dependencies for all active voice sessions."""

    def __init__(
        self,
        *,
        config: VoiceConfig | None = None,
        safety: SafetyChecker | None = None,
        agent: AgentHandler | None = None,
        escalator: StaffEscalator | None = None,
    ) -> None:
        self.config = config or VoiceConfig.from_env()
        self.safety: SafetyChecker = safety or StubSafetyChecker()
        self.agent: AgentHandler = agent or StubAgentHandler()
        self.escalator: StaffEscalator = escalator or StubStaffEscalator()
        self.event_bus = StubEventBus()
        self.metrics = TurnMetricsCollector(self.event_bus)
        self.audio_cache = AudioCache(sample_rate=self.config.sample_rate)
        self.dashboard_clients: set[WebSocket] = set()
        self.call_sockets: dict[str, WebSocket] = {}
        self.event_bus.subscribe(self._broadcast_event)

    async def startup(self) -> None:
        tts = create_tts_provider(self.config)
        use_live = not self.config.use_mock_providers and self.config.tts_provider != "mock"
        if use_live:
            await tts.connect("cache-warm")
        await self.audio_cache.warm(tts, use_provider=use_live)
        if use_live:
            await tts.close()

    async def _broadcast_event(self, envelope: EventEnvelope) -> None:
        if not self.dashboard_clients:
            return
        payload = json.dumps(envelope.to_dict())
        stale: list[WebSocket] = []
        for ws in list(self.dashboard_clients):
            try:
                await ws.send_text(payload)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.dashboard_clients.discard(ws)


runtime = VoiceRuntime()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await runtime.startup()
    yield


app = FastAPI(title="Vani Voice Server", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "mode": runtime.config.mode,
        "stt_provider": runtime.config.stt_provider,
        "tts_provider": runtime.config.tts_provider,
        "use_mock_providers": runtime.config.use_mock_providers,
        "audio_cache_warmed": runtime.audio_cache.is_warmed,
        "active_sessions": get_session_registry().list_session_ids(),
    }


@app.get("/api/voice/metrics")
async def get_metrics(session_id: str | None = None) -> dict[str, Any]:
    return {
        "summary": runtime.metrics.summary(session_id=session_id),
        "turns": [
            r for r in runtime.metrics.records if session_id is None or r.get("session_id") == session_id
        ],
    }


@app.post("/api/voice/proactive")
async def post_proactive(req: ProactiveRequest) -> dict[str, Any]:
    ok = await say_proactive(req.session_id, req.text)
    return {"ok": ok, "session_id": req.session_id}


@app.post("/api/voice/session/{session_id}/mode")
async def post_session_mode(session_id: str, req: ModeRequest) -> dict[str, Any]:
    session = get_session_registry().get(session_id)
    if session is None:
        return {"ok": False, "error": "session_not_found"}
    await session.set_mode(req.mode)
    return {"ok": True, "session_id": session_id, "mode": req.mode}


@app.post("/api/voice/session/{session_id}/sms")
async def post_mock_sms(session_id: str, req: SMSRequest) -> dict[str, Any]:
    """Push a mock OTP / confirmation SMS to the browser call client's phone panel."""
    ws = runtime.call_sockets.get(session_id)
    if ws is None:
        return {"ok": False, "error": "session_not_found"}
    await ws.send_text(
        json.dumps(
            {
                "type": "mock_sms",
                "sender": req.sender,
                "message": req.message,
                "ts": time.time(),
            }
        )
    )
    return {"ok": True, "session_id": session_id}


@app.websocket("/ws/events")
async def ws_events(websocket: WebSocket) -> None:
    await websocket.accept()
    runtime.dashboard_clients.add(websocket)
    try:
        # Replay recent metrics/events so newly opened dashboard panels render immediately
        for env in runtime.event_bus.history[-100:]:
            await websocket.send_text(json.dumps(env.to_dict()))
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        runtime.dashboard_clients.discard(websocket)


@app.websocket("/ws/call/{session_id}")
async def ws_call(websocket: WebSocket, session_id: str) -> None:
    await websocket.accept()
    if not runtime.audio_cache.is_warmed:
        await runtime.startup()

    runtime.call_sockets[session_id] = websocket
    send_lock = asyncio.Lock()

    async def send_audio(pcm16: bytes, turn_id: str | None, is_first: bool) -> None:
        async with send_lock:
            if is_first and turn_id is not None:
                await websocket.send_text(
                    json.dumps(
                        {
                            "type": "turn_audio_start",
                            "turn_id": turn_id,
                            "server_ts_ms": time.perf_counter() * 1000.0,
                        }
                    )
                )
            await websocket.send_bytes(pcm16)

    async def send_control(payload: dict[str, Any]) -> None:
        async with send_lock:
            await websocket.send_text(json.dumps(payload))

    session = VoiceSession(
        session_id=session_id,
        config=runtime.config,
        stt=create_stt_provider(runtime.config),
        tts=create_tts_provider(runtime.config),
        safety=runtime.safety,
        agent=runtime.agent,
        escalator=runtime.escalator,
        event_bus=runtime.event_bus,
        metrics=runtime.metrics,
        audio_cache=runtime.audio_cache,
        on_audio=send_audio,
        on_control=send_control,
    )
    registry = get_session_registry()
    registry.register(session)
    await session.start()

    try:
        await send_control(
            {
                "type": "session_ready",
                "session_id": session_id,
                "mode": session.mode,
                "sample_rate": runtime.config.sample_rate,
            }
        )
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                await session.push_audio(msg["bytes"])
            elif msg.get("text") is not None:
                data = json.loads(msg["text"])
                await _handle_client_control(session, data, send_control)
    except WebSocketDisconnect:
        pass
    finally:
        registry.unregister(session_id)
        runtime.call_sockets.pop(session_id, None)
        await session.close()


async def _handle_client_control(
    session: VoiceSession,
    data: dict[str, Any],
    send_control: Any,
) -> None:
    msg_type = data.get("type")
    if msg_type == "vad_start":
        await session.trigger_barge_in(reason="client_vad_start")
    elif msg_type == "vad_end":
        t0_ms = data.get("t0_ms")
        session.mark_vad_speech_end(t0_client_ms=float(t0_ms) if t0_ms is not None else None)
    elif msg_type == "audio_played":
        turn_id = data.get("turn_id")
        t_audio_ms = data.get("t_audio_ms")
        if turn_id and t_audio_ms is not None:
            await session.record_client_audio_played(str(turn_id), float(t_audio_ms))
    elif msg_type == "set_mode":
        mode_val = "naive" if data.get("mode") == "naive" else "optimized"
        await session.set_mode(mode_val)
    elif msg_type == "talk_to_person":
        await session.handle_talk_to_person()
    elif msg_type == "text_turn":
        text = str(data.get("text", "")).strip()
        lang = str(data.get("lang", "en"))
        t0_ms = data.get("t0_ms")
        if text:
            await session.inject_text_turn(
                text,
                lang=lang,
                t0_client_ms=float(t0_ms) if t0_ms is not None else None,
            )
    elif msg_type == "request_mock_otp":
        await send_control(
            {
                "type": "mock_sms",
                "sender": "VANI-HOSP",
                "message": "Your Vani Hospital verification OTP is 482910. Valid for 5 minutes.",
                "ts": time.time(),
            }
        )
    elif msg_type == "clock_ping":
        await send_control(
            {
                "type": "clock_pong",
                "client_ts_ms": data.get("client_ts_ms"),
                "server_ts_ms": time.perf_counter() * 1000.0,
            }
        )
