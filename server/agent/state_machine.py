from __future__ import annotations

from typing import Any

from server.agent.stubs.contracts import EventBus
from server.db.models import SessionRecord
from server.db.repository import DatabaseRepository

STATES: tuple[str, ...] = (
    "GREETING",
    "IDENTIFY",
    "VERIFY_DOB",
    "VERIFY_OTP",
    "INTENT",
    "AVAILABILITY",
    "BOOK",
    "RESCHEDULE",
    "CANCEL",
    "BED_INFO",
    "PHARMACY",
    "FAQ",
    "SLOT_SELECT",
    "HELD",
    "PAYMENT_PENDING",
    "CONFIRMED",
    "FOLLOWUP",
    "ESCALATED",
)

_INTENT_BRANCHES = {
    "AVAILABILITY",
    "BOOK",
    "RESCHEDULE",
    "CANCEL",
    "BED_INFO",
    "PHARMACY",
    "FAQ",
}

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "GREETING": {"IDENTIFY", "INTENT", "FAQ", "AVAILABILITY", "BED_INFO", "ESCALATED"},
    "IDENTIFY": {"VERIFY_DOB", "VERIFY_OTP", "FAQ", "INTENT", "ESCALATED"},
    "VERIFY_DOB": {"VERIFY_OTP", "IDENTIFY", "FAQ", "ESCALATED"},
    "VERIFY_OTP": {"INTENT", "BOOK", "RESCHEDULE", "CANCEL", "BED_INFO", "PHARMACY", "SLOT_SELECT", "FAQ", "ESCALATED"},
    "INTENT": _INTENT_BRANCHES | {"IDENTIFY", "SLOT_SELECT", "ESCALATED"},
    "AVAILABILITY": {"SLOT_SELECT", "BOOK", "RESCHEDULE", "IDENTIFY", "INTENT", "FAQ", "FOLLOWUP", "ESCALATED"},
    "BOOK": {"IDENTIFY", "SLOT_SELECT", "HELD", "FAQ", "INTENT", "ESCALATED"},
    "RESCHEDULE": {"IDENTIFY", "SLOT_SELECT", "CONFIRMED", "FAQ", "INTENT", "FOLLOWUP", "ESCALATED"},
    "CANCEL": {"IDENTIFY", "CONFIRMED", "FOLLOWUP", "FAQ", "INTENT", "ESCALATED"},
    "BED_INFO": {"IDENTIFY", "SLOT_SELECT", "HELD", "FAQ", "INTENT", "FOLLOWUP", "ESCALATED"},
    "PHARMACY": {"IDENTIFY", "FOLLOWUP", "FAQ", "INTENT", "ESCALATED"},
    "FAQ": _INTENT_BRANCHES | {"IDENTIFY", "VERIFY_DOB", "VERIFY_OTP", "SLOT_SELECT", "HELD", "PAYMENT_PENDING", "FOLLOWUP", "ESCALATED"},
    "SLOT_SELECT": {"HELD", "CONFIRMED", "FAQ", "BOOK", "RESCHEDULE", "BED_INFO", "INTENT", "ESCALATED"},
    "HELD": {"PAYMENT_PENDING", "CONFIRMED", "SLOT_SELECT", "FAQ", "FOLLOWUP", "ESCALATED"},
    "PAYMENT_PENDING": {"CONFIRMED", "HELD", "FAQ", "FOLLOWUP", "ESCALATED"},
    "CONFIRMED": {"FOLLOWUP", "INTENT", "FAQ", "BOOK", "RESCHEDULE", "CANCEL", "PHARMACY", "ESCALATED"},
    "FOLLOWUP": {"INTENT", "IDENTIFY", "GREETING", "FAQ", "BOOK", "RESCHEDULE", "CANCEL", "PHARMACY", "ESCALATED"} | _INTENT_BRANCHES,
    "ESCALATED": set(),
}


class InvalidStateTransition(ValueError):
    """Raised when code attempts a disallowed state transition."""


class PersistedStateMachine:
    """Code-enforced persisted FSM with topic-change task stashing."""

    def __init__(self, repo: DatabaseRepository, event_bus: EventBus) -> None:
        self.repo = repo
        self.event_bus = event_bus

    def can_transition(self, from_state: str, to_state: str) -> bool:
        if to_state == from_state:
            return True
        if to_state == "ESCALATED":
            return True
        return to_state in ALLOWED_TRANSITIONS.get(from_state, set())

    async def transition(
        self,
        session: SessionRecord,
        to_state: str,
        reason: str,
    ) -> SessionRecord:
        from_state = session.state
        if to_state not in STATES:
            raise InvalidStateTransition(f"Unknown state: {to_state}")
        if not self.can_transition(from_state, to_state):
            raise InvalidStateTransition(f"Transition not allowed: {from_state} -> {to_state}")

        if from_state != to_state:
            session.state = to_state
            await self.repo.save_session(session)
            await self.event_bus.emit(
                session.session_id,
                "state_change",
                {"from": from_state, "to": to_state, "reason": reason},
            )
        return session

    async def stash_task(
        self,
        session: SessionRecord,
        *,
        resume_state: str,
        intent: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        task: dict[str, Any] = {
            "resume_state": resume_state,
            "intent": intent,
            "collected_fields": dict(session.collected_fields),
        }
        if extra:
            task["extra"] = extra
        session.stashed_tasks.append(task)
        await self.repo.save_session(session)

    async def pop_stashed_task(self, session: SessionRecord) -> dict[str, Any] | None:
        if not session.stashed_tasks:
            return None
        task = session.stashed_tasks.pop()
        await self.repo.save_session(session)
        return task
