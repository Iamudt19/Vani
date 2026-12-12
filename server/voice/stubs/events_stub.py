"""Mock EventBus stub emitting sequenced, PII-masked dashboard events."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from typing import Any, Awaitable, Callable

from .escalation_stub import mask_fields, mask_pii_text
from .types import EventEnvelope, EventType

EventListener = Callable[[EventEnvelope], Awaitable[None] | None]


class StubEventBus:
    """In-memory sequenced event emitter matching the /contracts event schema."""

    def __init__(self) -> None:
        self._seq_by_session: dict[str, int] = defaultdict(int)
        self._listeners: list[EventListener] = []
        self.history: list[EventEnvelope] = []

    def subscribe(self, listener: EventListener) -> None:
        """Register an async or sync listener for emitted events."""
        self._listeners.append(listener)

    async def emit(
        self, session_id: str, event_type: EventType, payload: dict[str, Any]
    ) -> EventEnvelope:
        """Assign monotonic seq + ts, mask PII, record, and notify listeners."""
        self._seq_by_session[session_id] += 1
        seq = self._seq_by_session[session_id]
        sanitized = _sanitize_payload(payload)

        envelope = EventEnvelope(
            type=event_type,
            session_id=session_id,
            ts=time.time(),
            seq=seq,
            payload=sanitized,
        )
        self.history.append(envelope)

        for listener in list(self._listeners):
            result = listener(envelope)
            if asyncio.iscoroutine(result):
                await result

        return envelope


def _sanitize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, val in payload.items():
        if isinstance(val, dict):
            clean[key] = mask_fields(val)
        elif isinstance(val, str):
            clean[key] = mask_pii_text(val)
        else:
            clean[key] = val
    return clean
