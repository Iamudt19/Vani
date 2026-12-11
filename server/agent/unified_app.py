from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import sys
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from server.agent.stubs.contracts import EventEnvelope, EventType
from server.agent.stubs.knowledge_stub import MockKnowledgeService
from server.agent.stubs.safety_stub import MockSafetyService
from server.agent.stubs.voice_stub import MockVoiceService
from server.db.config import BackendSettings
from server.db.repository import DatabaseRepository
from server.tools.escalation import escalate_to_staff
from server.tools.hold_worker import HoldExpiryWorker
from server.tools.registry import ToolRegistry

from .api import create_backend_router
from .orchestrator import HospitalAgent


class _SyncSafetyAdapter:
    """Expose synchronous .check() for VoiceSession while preserving DeterministicSafetyChecker."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def check(self, text: str, lang: str = "en") -> Any:
        if hasattr(self._inner, "check_sync"):
            return self._inner.check_sync(text, lang)
        return self._inner.check(text, lang)


def _load_aman_services() -> tuple[Any, Any]:
    """Load Aman's real safety & knowledge modules if importable, else fall back to stubs."""
    aman_root = Path(__file__).resolve().parents[2] / "Aman"
    if aman_root.exists() and str(aman_root) not in sys.path:
        sys.path.insert(0, str(aman_root))
    try:
        from server.safety.checker import DeterministicSafetyChecker  # type: ignore
        from server.knowledge.retriever import ApprovedKnowledgeRetriever  # type: ignore

        return _SyncSafetyAdapter(DeterministicSafetyChecker()), ApprovedKnowledgeRetriever()
    except Exception:
        return MockSafetyService(), MockKnowledgeService()


def create_unified_app() -> FastAPI:
    """Compose Piyush's backend with Aman's safety/knowledge and Udit's voice server when Python>=3.10."""
    settings = BackendSettings.from_env()
    repo = DatabaseRepository(settings)
    safety, knowledge = _load_aman_services()

    voice_mod = None
    try:
        from server.voice import app as voice_app_mod  # type: ignore

        voice_mod = voice_app_mod
    except Exception:
        voice_mod = None

    if voice_mod is not None:
        voice_runtime = voice_mod.runtime

        class _VoiceBusAdapter:
            async def emit(self, session_id: str, event_type: EventType, payload: dict[str, Any]) -> EventEnvelope:
                env = await voice_runtime.event_bus.emit(session_id, event_type, payload)
                return EventEnvelope(
                    type=env.type,
                    session_id=env.session_id,
                    ts=env.ts,
                    seq=env.seq,
                    payload=env.payload,
                )

        class _VoiceProactiveAdapter:
            async def say_proactive(self, session_id: str, text: str) -> None:
                await voice_mod.say_proactive(session_id, text)

        class _EscalatorAdapter:
            async def escalate_to_staff(
                self,
                session_id: str,
                reason: str,
                urgency: str,
                summary: str,
                collected_fields: dict[str, Any],
            ) -> Any:
                return await escalate_to_staff(
                    repo,
                    event_bus,
                    session_id=session_id,
                    reason=reason,
                    urgency=urgency,
                    summary=summary,
                    collected_fields=collected_fields,
                )

        async def _push_sms_to_call_panel(session_id: str, sender: str, message: str) -> None:
            try:
                await voice_mod.post_mock_sms(session_id, voice_mod.SMSRequest(message=message, sender=sender))
            except Exception:
                pass

        event_bus: Any = _VoiceBusAdapter()
        voice: Any = _VoiceProactiveAdapter()
        registry = ToolRegistry(
            repo,
            event_bus,
            voice,
            settings,
            on_mock_sms=_push_sms_to_call_panel,
            on_mock_notification=_push_sms_to_call_panel,
        )
        agent = HospitalAgent(
            repo=repo,
            event_bus=event_bus,
            safety=safety,
            knowledge=knowledge,
            voice=voice,
            registry=registry,
            settings=settings,
        )
        voice_runtime.safety = safety
        voice_runtime.agent = agent
        voice_runtime.escalator = _EscalatorAdapter()

        worker = HoldExpiryWorker(repo, event_bus)
        app = voice_mod.app
        app.include_router(create_backend_router(agent))

        @app.on_event("startup")
        async def _start_hold_worker() -> None:
            worker.start()

        @app.on_event("shutdown")
        async def _stop_hold_worker() -> None:
            await worker.stop()

        return app

    # Standalone backend mode (also works on Python 3.9 where server/voice slots=True is unavailable)
    from server.agent.stubs.events_stub import MockEventBus

    event_bus = MockEventBus()
    voice = MockVoiceService()
    registry = ToolRegistry(repo, event_bus, voice, settings)
    agent = HospitalAgent(
        repo=repo,
        event_bus=event_bus,
        safety=safety,
        knowledge=knowledge,
        voice=voice,
        registry=registry,
        settings=settings,
    )
    worker = HoldExpiryWorker(repo, event_bus)

    @asynccontextmanager
    async def _lifespan(_: FastAPI):
        worker.start()
        try:
            yield
        finally:
            await worker.stop()

    app = FastAPI(title="Vani Hospital Receptionist Backend", version="0.1.0", lifespan=_lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(create_backend_router(agent))

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "vani-backend",
            "db_backend": settings.db_backend,
            "payment_mode": settings.hospital.payment_mode,
            "mock_mode": settings.mock_mode,
        }

    return app


app = create_unified_app()
