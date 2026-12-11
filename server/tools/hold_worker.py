from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import time

from server.agent.stubs.contracts import EventBus
from server.db.models import Hold
from server.db.repository import DatabaseRepository


class HoldExpiryWorker:
    """Background worker that releases unpaid expired holds and emits hold_update events."""

    def __init__(
        self,
        repo: DatabaseRepository,
        event_bus: EventBus,
        *,
        poll_interval_seconds: float = 5.0,
    ) -> None:
        self.repo = repo
        self.event_bus = event_bus
        self.poll_interval_seconds = poll_interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._running = False

    async def run_once(self, now_ts: float | None = None) -> list[Hold]:
        """Release all holds expired as of now_ts and emit hold_update + audit events."""
        expired = await self.repo.release_expired_holds(now_ts=now_ts if now_ts is not None else time.time())
        for hold in expired:
            expires_iso = datetime.fromtimestamp(hold.expires_at, tz=timezone.utc).isoformat()
            await self.event_bus.emit(
                hold.session_id,
                "hold_update",
                {
                    "hold_id": hold.id,
                    "resource_type": hold.resource_type,
                    "expires_at": expires_iso,
                    "status": "expired",
                },
            )
            await self.repo.add_audit(
                hold.session_id,
                "hold_worker",
                "hold_expired_released",
                {
                    "hold_id": hold.id,
                    "resource_type": hold.resource_type,
                    "resource_id": hold.resource_id,
                },
            )
        return expired

    async def _loop(self) -> None:
        while self._running:
            try:
                await self.run_once()
            except Exception:
                pass
            await asyncio.sleep(self.poll_interval_seconds)

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
