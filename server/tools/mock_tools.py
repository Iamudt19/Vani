from __future__ import annotations

from typing import Any

from server.agent.stubs.events_stub import MockEventBus
from server.agent.stubs.voice_stub import MockVoiceService
from server.db.config import BackendSettings
from server.db.repository import DatabaseRepository

from .payments import confirm_payment_transaction
from .registry import ToolRegistry
from .schemas import get_tool_schemas


class MockToolsFacade:
    """Zero-key standalone tool runner for Aman's /server/eval and Udit's /server/voice."""

    def __init__(self, settings: BackendSettings | None = None) -> None:
        self.settings = settings or BackendSettings(mock_mode=True, sqlite_path=":memory:")
        self.repo = DatabaseRepository(self.settings)
        self.event_bus = MockEventBus()
        self.voice = MockVoiceService()
        self.registry = ToolRegistry(self.repo, self.event_bus, self.voice, self.settings)

    def schemas(self) -> list[dict[str, Any]]:
        return get_tool_schemas(include_internal=True)

    async def call(self, session_id: str, tool_name: str, args: dict[str, Any]) -> Any:
        return await self.registry.call(session_id, tool_name, args)

    async def simulate_payment_success(self, session_id: str, hold_id: str | None = None) -> dict[str, Any]:
        return await confirm_payment_transaction(
            self.repo,
            self.event_bus,
            self.voice,
            session_id=session_id,
            hold_id=hold_id,
            source="mock_facade",
        )
