"""Accountable staff escalation & handoff service (ringing -> staff_accepted | no_answer)."""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

from contracts import EventBus, HandoffPacket
from server.db import HospitalRepository
from server.safety import build_handoff_packet

StaffConnectProbe = Callable[[dict[str, Any]], Awaitable[str | None]]


class StaffEscalationService:
    """Separates ringing, verified staff_accepted, and no_answer with accountable routing."""

    def __init__(
        self,
        repo: HospitalRepository,
        event_bus: EventBus,
        *,
        staff_connect_probe: StaffConnectProbe | None = None,
        connect_timeout_sec: float = 0.25,
    ) -> None:
        self._repo = repo
        self._bus = event_bus
        self._probe = staff_connect_probe
        self._timeout = connect_timeout_sec

    def set_staff_probe(self, probe: StaffConnectProbe | None) -> None:
        self._probe = probe

    async def escalate_to_staff(
        self,
        session_id: str,
        reason: str,
        urgency: str,
        summary: str,
        collected_fields: dict[str, Any],
        last_5_turns: list[dict[str, str]] | None = None,
    ) -> HandoffPacket:
        """Ring staff; mark connected ONLY on verified acceptance; otherwise assign policy queue."""
        safe_urgency = urgency if urgency in {"emergency", "urgent", "normal"} else "urgent"
        base_pkt = build_handoff_packet(
            session_id=session_id,
            reason=reason,
            urgency=safe_urgency,  # type: ignore[arg-type]
            summary=summary,
            collected_fields=collected_fields,
            turns=last_5_turns or [],
        )

        is_urgent = safe_urgency in {"emergency", "urgent"}
        default_queue = "urgent_triage_escalation" if is_urgent else "front_desk_routine_queue"
        default_owner = "triage_charge_nurse" if is_urgent else "front_desk_supervisor"

        ring_rec = self._repo.create_handoff_ringing(
            session_id=session_id,
            reason=base_pkt.reason,
            urgency=base_pkt.urgency,
            summary=base_pkt.summary,
            queue=default_queue,
            assigned_owner=default_owner,
        )
        handoff_id = ring_rec["handoff_id"]

        await self._bus.emit(
            session_id,
            "escalation",
            {
                "handoff_id": handoff_id,
                "reason": base_pkt.reason,
                "urgency": base_pkt.urgency,
                "status": "ringing",
                "queue": default_queue,
                "assigned_owner": default_owner,
                "summary": base_pkt.summary,
                "collected_fields": base_pkt.collected_fields,
                "last_5_turns": base_pkt.last_5_turns,
            },
        )

        connected_staff_id: str | None = None
        final_status = "no_answer"
        if self._probe is not None:
            try:
                connected_staff_id = await asyncio.wait_for(
                    self._probe({"handoff_id": handoff_id, "session_id": session_id, "reason": reason, "urgency": safe_urgency}),
                    timeout=self._timeout,
                )
                if connected_staff_id and str(connected_staff_id).strip():
                    final_status = "staff_accepted"
                    connected_staff_id = str(connected_staff_id).strip()
            except asyncio.TimeoutError:
                connected_staff_id = None
                final_status = "no_answer"

        if final_status == "staff_accepted" and connected_staff_id:
            queue = "live_staff_connected"
            owner = connected_staff_id
            caller_text = f"Connected you to staff member {connected_staff_id}. Please go ahead."
        elif is_urgent:
            queue = "urgent_triage_escalation"
            owner = "triage_charge_nurse"
            # Never promise a routine callback for urgent cases
            caller_text = (
                "No staff member picked up right now. Your urgent case is escalated to the on-duty triage charge nurse; "
                "if this is a medical emergency please call 108 or go to the nearest emergency room immediately."
            )
        else:
            queue = "front_desk_routine_queue"
            owner = "front_desk_supervisor"
            caller_text = (
                "No staff member answered right now. I have logged a tracked request with the front desk supervisor."
            )

        self._repo.finalize_handoff(
            handoff_id,
            status=final_status,
            staff_id=connected_staff_id,
            queue=queue,
            assigned_owner=owner,
            caller_notified_text=caller_text,
        )

        packet = HandoffPacket(
            handoff_id=handoff_id,
            session_id=session_id,
            reason=base_pkt.reason,
            urgency=base_pkt.urgency,  # type: ignore[arg-type]
            summary=base_pkt.summary,
            collected_fields=base_pkt.collected_fields,
            last_5_turns=base_pkt.last_5_turns,
            created_at=base_pkt.created_at,
            status=final_status,  # type: ignore[arg-type]
            queue=queue,
            assigned_owner=owner,
            staff_id=connected_staff_id,
            caller_notified_text=caller_text,
        )

        await self._bus.emit(
            session_id,
            "escalation",
            {
                "handoff_id": packet.handoff_id,
                "reason": packet.reason,
                "urgency": packet.urgency,
                "status": packet.status,
                "queue": packet.queue,
                "assigned_owner": packet.assigned_owner,
                "staff_id": packet.staff_id,
                "caller_notified_text": packet.caller_notified_text,
                "summary": packet.summary,
                "collected_fields": packet.collected_fields,
                "last_5_turns": packet.last_5_turns,
            },
        )
        await self._bus.emit(
            session_id,
            "audit",
            {
                "actor": connected_staff_id or "handoff_router",
                "action": f"handoff_{final_status}",
                "detail_masked": f"id={handoff_id} owner={owner} queue={queue}",
            },
        )
        return packet
