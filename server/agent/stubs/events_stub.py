from __future__ import annotations

import asyncio
from collections import defaultdict
import time
from typing import Any

from .contracts import EventEnvelope, EventType


class MockEventBus:
    """In-process stub for dashboard WebSocket events with per-session monotonic seq."""

    def __init__(self) -> None:
        self._seq: dict[str, int] = defaultdict(int)
        self._events: list[EventEnvelope] = []
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    async def emit(
        self,
        session_id: str,
        event_type: EventType,
        payload: dict[str, Any],
    ) -> EventEnvelope:
        async with self._get_lock():
            self._seq[session_id] += 1
            envelope = EventEnvelope(
                type=event_type,
                session_id=session_id,
                ts=time.time(),
                seq=self._seq[session_id],
                payload=dict(payload),
            )
            self._events.append(envelope)
            return envelope

    def list_events(self, session_id: str | None = None) -> list[EventEnvelope]:
        if session_id is None:
            return list(self._events)
        return [ev for ev in self._events if ev.session_id == session_id]

    def clear(self) -> None:
        self._seq.clear()
        self._events.clear()
