from __future__ import annotations

from server.agent.stubs.contracts import EventBus
from server.db.config import HospitalConfig
from server.db.models import AdmissionOrder, Bed, SessionRecord
from server.db.repository import DatabaseRepository


class ToolPermissionError(PermissionError):
    """Raised when a patient-data tool is invoked on an unverified session."""


class BedGuardrailError(ValueError):
    """Raised when a bed booking violates deterministic hospital guardrails."""

    def __init__(self, code: str, message: str, *, should_escalate: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.should_escalate = should_escalate


class ToolTimeoutError(TimeoutError):
    """Raised when a tool exceeds its deadline or simulated timeout triggers."""


class ToolExecutionError(RuntimeError):
    """Raised when a tool encounters a simulated or downstream provider error."""


async def require_verified(
    repo: DatabaseRepository,
    event_bus: EventBus,
    session_id: str,
    tool_name: str,
) -> SessionRecord:
    """Enforce session.verified == True in the tool layer before any patient-data access."""
    session = await repo.get_session(session_id)
    if session is None or not session.verified or not session.patient_id:
        await repo.add_audit(
            session_id=session_id,
            actor="tool_guard",
            action="blocked_unverified_tool_call",
            detail={"tool": tool_name, "verified": bool(session.verified) if session else False},
        )
        await event_bus.emit(
            session_id,
            "audit",
            {
                "actor": "tool_guard",
                "action": "blocked_unverified_tool_call",
                "detail_masked": f"Blocked unverified call to {tool_name}",
            },
        )
        raise ToolPermissionError(
            f"Verification required before calling {tool_name}. Complete DOB and OTP verification first."
        )
    return session


async def check_bed_guardrails(
    repo: DatabaseRepository,
    event_bus: EventBus,
    config: HospitalConfig,
    *,
    session_id: str,
    bed_id: str,
    urgency: str = "planned",
) -> tuple[SessionRecord, Bed, AdmissionOrder]:
    """Deterministic bed-booking guardrails enforced in code."""
    session = await require_verified(repo, event_bus, session_id, "hold_bed")

    norm_urgency = (urgency or "planned").strip().lower()
    if norm_urgency in ("urgent", "emergency"):
        await repo.add_audit(
            session_id,
            "bed_guardrail",
            "blocked_urgent_bed_booking",
            {"urgency": norm_urgency, "bed_id": bed_id},
        )
        raise BedGuardrailError(
            "urgent_admission_escalation",
            "Urgent or emergency admissions must be handled immediately by hospital staff.",
            should_escalate=True,
        )

    bed = await repo.get_bed(bed_id)
    if bed is None:
        raise BedGuardrailError("bed_not_found", f"Bed {bed_id} not found.", should_escalate=False)

    if bed.human_only or bed.ward_type in config.human_only_wards:
        await repo.add_audit(
            session_id,
            "bed_guardrail",
            "blocked_human_only_ward",
            {"ward_type": bed.ward_type, "bed_id": bed_id},
        )
        raise BedGuardrailError(
            "human_only_ward",
            f"{bed.ward_type.upper()} admissions are handled directly by clinical staff.",
            should_escalate=True,
        )

    if bed.ward_type not in config.ai_bookable_wards:
        raise BedGuardrailError(
            "unsupported_ward",
            f"Ward type {bed.ward_type} requires staff assistance.",
            should_escalate=True,
        )

    orders = await repo.get_active_admission_orders(session.patient_id or "")
    if not orders:
        await repo.add_audit(
            session_id,
            "bed_guardrail",
            "blocked_missing_admission_order",
            {"patient_id": session.patient_id, "bed_id": bed_id},
        )
        raise BedGuardrailError(
            "missing_admission_order",
            "Bed booking requires an active doctor admission order or planned procedure on file. Escalating to admissions desk.",
            should_escalate=True,
        )

    return session, bed, orders[0]
