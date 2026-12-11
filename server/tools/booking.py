from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from server.agent.stubs.contracts import EventBus
from server.db.config import HospitalConfig
from server.db.repository import DatabaseRepository

from .escalation import escalate_to_staff
from .guardrails import BedGuardrailError, check_bed_guardrails, require_verified


def _iso_ts(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


async def hold_slot(
    repo: DatabaseRepository,
    event_bus: EventBus,
    config: HospitalConfig,
    *,
    session_id: str,
    slot_id: str,
) -> dict[str, Any]:
    """Place a 12-minute hold on an available OPD slot (requires verified session)."""
    session = await require_verified(repo, event_bus, session_id, "hold_slot")
    slot = await repo.get_slot(slot_id)
    if slot is None:
        return {"ok": False, "error": "slot_not_found", "slot_id": slot_id}

    try:
        hold = await repo.create_hold_atomic(
            session_id=session_id,
            patient_id=session.patient_id or "",
            resource_type="slot",
            resource_id=slot_id,
            ttl_seconds=config.hold_ttl_seconds,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "slot_id": slot_id}

    session.active_hold_id = hold.id
    session.collected_fields["resource_type"] = "slot"
    session.collected_fields["resource_id"] = slot_id
    session.collected_fields["hold_id"] = hold.id
    await repo.save_session(session)

    await event_bus.emit(
        session_id,
        "hold_update",
        {
            "hold_id": hold.id,
            "resource_type": "slot",
            "expires_at": _iso_ts(hold.expires_at),
            "status": "held",
        },
    )
    await repo.add_audit(
        session_id,
        "booking",
        "slot_held",
        {"hold_id": hold.id, "slot_id": slot_id, "ttl_seconds": config.hold_ttl_seconds},
    )
    return {
        "ok": True,
        "hold_id": hold.id,
        "resource_type": "slot",
        "slot_id": slot.id,
        "doctor_name": slot.doctor_name,
        "department": slot.department_name,
        "scheduled_at": f"{slot.slot_date} {slot.start_time}",
        "expires_at": _iso_ts(hold.expires_at),
        "ttl_seconds": config.hold_ttl_seconds,
    }


async def hold_bed(
    repo: DatabaseRepository,
    event_bus: EventBus,
    config: HospitalConfig,
    *,
    session_id: str,
    bed_id: str,
    urgency: str = "planned",
) -> dict[str, Any]:
    """Place a 12-minute hold on an available non-ICU bed after guardrail checks."""
    try:
        session, bed, order = await check_bed_guardrails(
            repo,
            event_bus,
            config,
            session_id=session_id,
            bed_id=bed_id,
            urgency=urgency,
        )
    except BedGuardrailError as exc:
        if exc.should_escalate:
            packet = await escalate_to_staff(
                repo,
                event_bus,
                session_id=session_id,
                reason=exc.code,
                urgency="urgent" if "urgent" in exc.code else "normal",
                summary=str(exc),
                collected_fields={"requested_bed_id": bed_id, "requested_urgency": urgency},
            )
            return {
                "ok": False,
                "error": exc.code,
                "message": str(exc),
                "escalated": True,
                "handoff_id": packet.handoff_id,
            }
        return {"ok": False, "error": exc.code, "message": str(exc), "escalated": False}

    try:
        hold = await repo.create_hold_atomic(
            session_id=session_id,
            patient_id=session.patient_id or "",
            resource_type="bed",
            resource_id=bed_id,
            ttl_seconds=config.hold_ttl_seconds,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "bed_id": bed_id}

    session.active_hold_id = hold.id
    session.collected_fields["resource_type"] = "bed"
    session.collected_fields["resource_id"] = bed_id
    session.collected_fields["hold_id"] = hold.id
    session.collected_fields["admission_order_id"] = order.id
    await repo.save_session(session)

    await event_bus.emit(
        session_id,
        "hold_update",
        {
            "hold_id": hold.id,
            "resource_type": "bed",
            "expires_at": _iso_ts(hold.expires_at),
            "status": "held",
        },
    )
    await repo.add_audit(
        session_id,
        "booking",
        "bed_held",
        {"hold_id": hold.id, "bed_id": bed_id, "order_id": order.id},
    )
    return {
        "ok": True,
        "hold_id": hold.id,
        "resource_type": "bed",
        "bed_id": bed.id,
        "bed_number": bed.bed_number,
        "ward_name": bed.ward_name,
        "ward_type": bed.ward_type,
        "procedure_name": order.procedure_name,
        "expires_at": _iso_ts(hold.expires_at),
        "ttl_seconds": config.hold_ttl_seconds,
    }


async def reschedule_appointment(
    repo: DatabaseRepository,
    event_bus: EventBus,
    *,
    session_id: str,
    appointment_id: str,
    new_slot_id: str,
) -> dict[str, Any]:
    """Reschedule an existing appointment to a new available slot (verified only)."""
    session = await require_verified(repo, event_bus, session_id, "reschedule_appointment")
    try:
        updated = await repo.reschedule_appointment_atomic(
            appointment_id=appointment_id,
            patient_id=session.patient_id or "",
            new_slot_id=new_slot_id,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    await repo.add_audit(
        session_id,
        "booking",
        "appointment_rescheduled",
        {"appointment_id": updated.id, "new_slot_id": new_slot_id, "scheduled_at": updated.scheduled_at},
    )
    await event_bus.emit(
        session_id,
        "audit",
        {
            "actor": "booking",
            "action": "appointment_rescheduled",
            "detail_masked": f"Rescheduled appointment {updated.id} to {updated.scheduled_at}",
        },
    )
    return {
        "ok": True,
        "appointment_id": updated.id,
        "new_slot_id": updated.resource_id,
        "scheduled_at": updated.scheduled_at,
        "status": updated.status,
    }


async def cancel_appointment(
    repo: DatabaseRepository,
    event_bus: EventBus,
    *,
    session_id: str,
    appointment_id: str,
    reason: str = "caller_requested",
) -> dict[str, Any]:
    """Cancel an existing appointment and free the underlying slot/bed (verified only)."""
    session = await require_verified(repo, event_bus, session_id, "cancel_appointment")
    try:
        cancelled = await repo.cancel_appointment_atomic(
            appointment_id=appointment_id,
            patient_id=session.patient_id or "",
            reason=reason,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    await repo.add_audit(
        session_id,
        "booking",
        "appointment_cancelled",
        {"appointment_id": cancelled.id, "reason": reason},
    )
    await event_bus.emit(
        session_id,
        "audit",
        {
            "actor": "booking",
            "action": "appointment_cancelled",
            "detail_masked": f"Cancelled appointment {cancelled.id}",
        },
    )
    return {
        "ok": True,
        "appointment_id": cancelled.id,
        "status": cancelled.status,
    }
