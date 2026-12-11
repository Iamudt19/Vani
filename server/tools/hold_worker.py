"""Async background worker releasing expired unpaid slot/bed holds."""

from __future__ import annotations

import asyncio

from contracts import EventBus
from server.db import HospitalRepository


class HoldExpiryWorker:
    """Periodically expires unpaid holds past TTL and notifies dashboard."""

    def __init__(
        self,
        repo: HospitalRepository,
        event_bus: EventBus,
        *,
        interval_sec: float = 5.0,
    ) -> None:
        self._repo = repo
        self._bus = event_bus
        self._interval = interval_sec
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def run_once(self) -> int:
        released = self._repo.release_expired_holds()
        for item in released:
            await self._bus.emit(
                item["session_id"],
                "hold_update",
                {
                    "hold_id": item["hold_id"],
                    "resource_type": item["resource_type"],
                    "expires_at": item["expires_at"],
                    "status": "expired",
                },
            )
            await self._bus.emit(
                item["session_id"],
                "audit",
                {
                    "actor": "hold_worker",
                    "action": "hold_expired",
                    "detail_masked": f"hold={item['hold_id']} type={item['resource_type']}",
                },
            )
        return len(released)

    async def _loop(self) -> None:
        while True:
            await self.run_once()
            await asyncio.sleep(self._interval)
