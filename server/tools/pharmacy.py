from __future__ import annotations

from typing import Any

from server.agent.stubs.contracts import EventBus
from server.db.repository import DatabaseRepository

from .guardrails import require_verified


async def check_pharmacy(
    repo: DatabaseRepository,
    event_bus: EventBus,
    *,
    session_id: str,
    prescription_id: str | None = None,
    medication_name: str | None = None,
) -> dict[str, Any]:
    """Return prescription refill/stock status only (no dosage or medical advice)."""
    session = await require_verified(repo, event_bus, session_id, "check_pharmacy")
    prescriptions = await repo.list_prescriptions(
        session.patient_id or "",
        prescription_id=prescription_id,
        medication_name=medication_name,
    )
    await repo.add_audit(
        session_id,
        "pharmacy",
        "checked_pharmacy_status",
        {"count": len(prescriptions)},
    )
    return {
        "ok": True,
        "count": len(prescriptions),
        "prescriptions": [
            {
                "prescription_id": rx.id,
                "medication_name": rx.medication_name,
                "refill_status": rx.refill_status,
                "refills_remaining": rx.refills_remaining,
                "pharmacy_note": rx.pharmacy_note,
            }
            for rx in prescriptions
        ],
    }
