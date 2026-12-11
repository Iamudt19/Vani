from __future__ import annotations

import time
from typing import Any
import uuid

from server.agent.stubs.contracts import EventBus, HandoffPacket
from server.db.masking import mask_payload
from server.db.repository import DatabaseRepository


async def escalate_to_staff(
    repo: DatabaseRepository,
    event_bus: EventBus,
    *,
    session_id: str,
    reason: str,
    urgency: str = "normal",
    summary: str = "",
    collected_fields: dict[str, Any] | None = None,
) -> HandoffPacket:
    """Create a masked HandoffPacket, transition session to ESCALATED, and emit events."""
    session = await repo.get_or_create_session(session_id)
    prev_state = session.state
    last_5 = [
        {"role": t.get("role", "user"), "text": str(mask_payload(t.get("text", "")))}
        for t in session.turns[-5:]
    ]
    merged_fields = dict(session.collected_fields)
    if collected_fields:
        merged_fields.update(collected_fields)
    masked_fields = mask_payload(merged_fields)
    masked_summary = str(mask_payload(summary or reason))

    norm_urgency = urgency if urgency in ("emergency", "urgent", "normal") else "normal"
    packet = HandoffPacket(
        handoff_id=f"hof_{uuid.uuid4().hex[:10]}",
        session_id=session_id,
        reason=reason,
        urgency=norm_urgency,  # type: ignore[arg-type]
        summary=masked_summary,
        collected_fields=masked_fields if isinstance(masked_fields, dict) else {},
        last_5_turns=last_5,
        created_at=time.time(),
    )

    if prev_state != "ESCALATED":
        session.state = "ESCALATED"
        await repo.save_session(session)
        await event_bus.emit(
            session_id,
            "state_change",
            {"from": prev_state, "to": "ESCALATED", "reason": reason},
        )

    await repo.add_audit(
        session_id,
        "system",
        "escalated_to_staff",
        {"handoff_id": packet.handoff_id, "reason": reason, "urgency": norm_urgency},
    )
    await event_bus.emit(
        session_id,
        "escalation",
        {
            "handoff_id": packet.handoff_id,
            "reason": packet.reason,
            "urgency": packet.urgency,
            "summary": packet.summary,
            "collected_fields": packet.collected_fields,
            "last_5_turns": packet.last_5_turns,
        },
    )
    return packet
