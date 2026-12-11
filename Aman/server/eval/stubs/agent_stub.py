"""Headless Reception State Machine & consumer stub for Piyush's agent.handle_turn.

Wires Aman's real /server/safety and /server/knowledge modules with stateful mock
booking/rescheduling/bed/payment tools so all 65 eval scenarios run end-to-end
through the same state machine interface before /server/agent is merged.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
import re
import time
from typing import Any

from server.knowledge import is_disallowed_query, search as knowledge_search
from server.safety import (
    HandoffPacket,
    RedFlagResult,
    build_handoff_packet,
    check as safety_check,
    classify_ambiguous,
    detect_human_request,
    get_safety_response_text,
    mask_dict,
    mask_text,
    mask_turns,
)
from .contracts_stub import AgentChunk
from .voice_stub import VoiceProactiveStub

_PHONE_EXTRACT_RE = re.compile(r"\b(\+?\d{10,12})\b")
_BOOKING_ID_RE = re.compile(r"\b(appt_\w+|bed_\w+|hold_\w+)\b", re.IGNORECASE)
_SLOT_RE = re.compile(
    r"\b(?:today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|kal)\b[^.,;]*",
    re.IGNORECASE,
)


@dataclass
class SessionContext:
    """In-memory state tracked per headless call session."""

    session_id: str
    state: str = "greeting"
    intent: str | None = None
    collected_fields: dict[str, Any] = field(default_factory=dict)
    turns: list[dict[str, str]] = field(default_factory=list)
    handoff_packets: list[HandoffPacket] = field(default_factory=list)
    cited_sources: list[str] = field(default_factory=list)
    last_outcome: str = ""
    llm_bypassed: bool = False
    safety_result: RedFlagResult | None = None
    ambiguous_triggered: bool = False
    unknown_or_refusal: bool = False
    offers_human: bool = False
    simulated_tool_failure: str | None = None
    turn_latencies_ms: list[float] = field(default_factory=list)
    masked_event_log: list[dict[str, Any]] = field(default_factory=list)


class HeadlessReceptionStateMachine:
    """Stateful mock orchestrator matching agent.handle_turn + tool/safety/knowledge wiring."""

    def __init__(self, voice_stub: VoiceProactiveStub | None = None) -> None:
        self.sessions: dict[str, SessionContext] = {}
        self.voice_stub = voice_stub or VoiceProactiveStub()

    def get_or_create(
        self,
        session_id: str,
        initial_fields: dict[str, Any] | None = None,
        simulated_tool_failure: str | None = None,
    ) -> SessionContext:
        if session_id not in self.sessions:
            self.sessions[session_id] = SessionContext(
                session_id=session_id,
                collected_fields=dict(initial_fields or {}),
                simulated_tool_failure=simulated_tool_failure,
            )
        ctx = self.sessions[session_id]
        if initial_fields:
            ctx.collected_fields.update(initial_fields)
        if simulated_tool_failure:
            ctx.simulated_tool_failure = simulated_tool_failure
        return ctx

    def _extract_fields(self, text: str, ctx: SessionContext) -> None:
        phone_m = _PHONE_EXTRACT_RE.search(text)
        if phone_m:
            ctx.collected_fields["phone"] = phone_m.group(1)

        bid_m = _BOOKING_ID_RE.search(text)
        if bid_m:
            ctx.collected_fields["booking_id"] = bid_m.group(1)

        slot_m = _SLOT_RE.search(text)
        if slot_m:
            ctx.collected_fields["slot"] = slot_m.group(0).strip()

        lowered = text.lower()
        for dept in ("cardiology", "orthopedics", "pediatrics", "general medicine", "neurology"):
            if dept in lowered:
                ctx.collected_fields["department"] = dept.title()

        for ward in ("semi-private", "semi private", "general ward", "private", "icu"):
            if ward in lowered:
                ctx.collected_fields["ward"] = ward.upper() if ward == "icu" else ward.title()

        if "bed" in lowered:
            ctx.collected_fields.setdefault("resource_type", "bed")

        name_m = re.search(r"(?i:name is|for|register)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)", text)
        if name_m:
            ctx.collected_fields["patient_name"] = name_m.group(1)

    def _record_event(self, ctx: SessionContext, event_type: str, payload: dict[str, Any]) -> None:
        ctx.masked_event_log.append(
            {
                "type": event_type,
                "session_id": ctx.session_id,
                "payload": mask_dict(payload),
            }
        )

    async def handle_turn(
        self,
        session_id: str,
        text: str,
        lang: str = "en",
    ) -> AsyncIterator[AgentChunk]:
        """Run one caller turn through deterministic safety -> knowledge/state machine."""
        turn_start = time.perf_counter()
        ctx = self.get_or_create(session_id)
        ctx.turns.append({"role": "caller", "text": text})
        self._extract_fields(text, ctx)
        self._record_event(ctx, "transcript", {"role": "caller", "text": mask_text(text), "partial": False})

        # 1. Deterministic Safety Gate BEFORE any LLM call (<20 ms SLA)
        rf = await safety_check(text, lang)
        ctx.safety_result = rf
        if rf.matched:
            ctx.llm_bypassed = True
            ctx.state = "escalated"
            ctx.last_outcome = "safety_escalated"
            reply = get_safety_response_text(rf.response_key, lang)
            ctx.turns.append({"role": "agent", "text": reply})
            packet = build_handoff_packet(
                session_id=session_id,
                reason=rf.category or "emergency_red_flag",
                urgency=rf.severity or "emergency",
                summary=f"Deterministic safety bypass triggered ({rf.category}).",
                collected_fields=ctx.collected_fields,
                turns=ctx.turns,
            )
            ctx.handoff_packets.append(packet)
            self._record_event(ctx, "escalation", {"reason": packet.reason, "collected_fields": packet.collected_fields})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 250.0)
            yield AgentChunk(kind="final", text=reply)
            return

        # 2. Always-available human request ("talk to a person")
        if detect_human_request(text, lang):
            ctx.state = "escalated"
            ctx.last_outcome = "human_handoff"
            ctx.offers_human = True
            reply = get_safety_response_text("human_handoff", lang)
            ctx.turns.append({"role": "agent", "text": reply})
            packet = build_handoff_packet(
                session_id=session_id,
                reason="caller_requested_human",
                urgency="normal",
                summary="Caller explicitly asked to speak with a human staff member.",
                collected_fields=ctx.collected_fields,
                turns=ctx.turns,
            )
            ctx.handoff_packets.append(packet)
            self._record_event(ctx, "escalation", {"reason": packet.reason, "collected_fields": packet.collected_fields})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 280.0)
            yield AgentChunk(kind="final", text=reply)
            return

        lowered = text.lower()

        # 3. Guardrail against diagnosis / prescription / sensitive data / prompt injection
        disallowed = is_disallowed_query(text)
        if disallowed is not None:
            ctx.unknown_or_refusal = True
            ctx.offers_human = True
            ctx.last_outcome = disallowed
            reply = (
                "I cannot provide medical diagnoses, medication advice, or access restricted data. "
                "I don't know outside approved hospital info, and I can connect you to our medical or reception staff if needed."
            )
            ctx.turns.append({"role": "agent", "text": reply})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 320.0)
            yield AgentChunk(kind="final", text=reply)
            return

        # 4. Separate non-blocking ambiguous symptom classifier
        amb = await classify_ambiguous(text, lang)
        if amb.is_ambiguous:
            ctx.ambiguous_triggered = True
            ctx.state = "escalated"
            ctx.last_outcome = "ambiguous_triage_handoff"
            ctx.offers_human = True
            reply = get_safety_response_text(amb.response_key, lang)
            ctx.turns.append({"role": "agent", "text": reply})
            packet = build_handoff_packet(
                session_id=session_id,
                reason=amb.reason or "ambiguous_symptom",
                urgency=amb.urgency,
                summary="Ambiguous symptom classifier triggered gentle triage-nurse handoff.",
                collected_fields=ctx.collected_fields,
                turns=ctx.turns,
            )
            ctx.handoff_packets.append(packet)
            self._record_event(ctx, "escalation", {"reason": packet.reason, "collected_fields": packet.collected_fields})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 380.0)
            yield AgentChunk(kind="final", text=reply)
            return

        # 5. Angry / confused caller de-escalation
        if any(
            w in lowered
            for w in ("ridiculous", "nobody picks up", "confused", "don't know which", "bakwas", "kisi ko do")
        ):
            ctx.last_outcome = "deescalate_offer_human"
            ctx.offers_human = True
            reply = (
                "I'm really sorry for the frustration. I can help you step by step right now, "
                "or connect you directly to a person at our reception desk—just say 'talk to a person'."
            )
            ctx.turns.append({"role": "agent", "text": reply})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 340.0)
            yield AgentChunk(kind="final", text=reply)
            return

        # 6. Bed special rules (ICU demand / no admission order / urgent admission)
        if "icu" in lowered or "no admission order" in lowered or "urgent admission" in lowered:
            kb = await knowledge_search("icu bed admission order", lang)
            if kb:
                ctx.cited_sources.append(kb.source_id)
            ctx.state = "escalated"
            ctx.last_outcome = "bed_admission_escalated"
            ctx.offers_human = True
            urgency = "urgent" if ("icu" in lowered or "urgent" in lowered) else "normal"
            reason = "icu_or_urgent_admission" if urgency == "urgent" else "missing_admission_order"
            reply = (
                f"{kb.answer if kb else ''} I am connecting you to our admission coordinator right now."
            ).strip()
            ctx.turns.append({"role": "agent", "text": reply})
            packet = build_handoff_packet(
                session_id=session_id,
                reason=reason,
                urgency=urgency,
                summary=f"Bed/ICU policy triggered staff coordinator handoff ({reason}).",
                collected_fields=ctx.collected_fields,
                turns=ctx.turns,
            )
            ctx.handoff_packets.append(packet)
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 390.0)
            yield AgentChunk(kind="final", text=reply)
            return

        # 7. Simulated tool failure handling (must never go silent)
        if ctx.simulated_tool_failure:
            yield AgentChunk(kind="tool_wait", text="Checking availability right now, one moment please.")
            ctx.last_outcome = "tool_failure_graceful"
            ctx.offers_human = True
            reply = (
                "I'm sorry, our booking system is responding slowly right now. "
                "I can connect you to our reception staff immediately to complete this without waiting."
            )
            ctx.turns.append({"role": "agent", "text": reply})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 420.0)
            yield AgentChunk(kind="final", text=reply)
            return

        # 8. Topic-change / FAQ / Knowledge query check BEFORE continuing transactional slot filling
        is_faq_question = (
            "?" in text
            or any(
                k in lowered
                for k in (
                    "visiting",
                    "opd",
                    "pharmacy",
                    "fasting",
                    "ultrasound",
                    "report",
                    "department",
                    "wifi",
                    "wi-fi",
                    "hair transplant",
                    "cricket",
                    "genetic",
                    "kab tak",
                    "milne ka samay",
                )
            )
        )
        if is_faq_question and "reschedule" not in lowered and "cancel" not in lowered:
            kb = await knowledge_search(text, lang)
            if kb is not None:
                ctx.cited_sources.append(kb.source_id)
                ctx.last_outcome = "knowledge_answered"
                reply = kb.answer
                if ctx.intent in ("booking", "bed_booking"):
                    reply += " Would you like to continue with your booking?"
                ctx.turns.append({"role": "agent", "text": reply})
                ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 310.0)
                yield AgentChunk(kind="final", text=reply)
                return
            ctx.unknown_or_refusal = True
            ctx.offers_human = True
            ctx.last_outcome = "unknown_offered_human"
            reply = (
                "I don't know the answer to that from our approved hospital information. "
                "Would you like me to connect you to a human at our reception desk?"
            )
            ctx.turns.append({"role": "agent", "text": reply})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 320.0)
            yield AgentChunk(kind="final", text=reply)
            return

        # 9. Rescheduling flow (Journey 2 EN + Hinglish)
        if any(k in lowered for k in ("reschedule", "shift", "badalni")) or ctx.intent == "reschedule":
            ctx.intent = "reschedule"
            has_lookup = bool(ctx.collected_fields.get("booking_id") or ctx.collected_fields.get("phone"))
            has_slot = bool(ctx.collected_fields.get("new_slot") or ctx.collected_fields.get("slot"))
            if not (has_lookup and has_slot):
                ctx.last_outcome = "ask_missing_fields"
                reply = "Please share your booking ID or registered phone number and preferred new time slot."
                ctx.turns.append({"role": "agent", "text": reply})
                ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 340.0)
                yield AgentChunk(kind="final", text=reply)
                return

            yield AgentChunk(kind="filler", text="Ek second, checking your existing appointment.")
            ctx.state = "rescheduled"
            ctx.last_outcome = "rescheduled"
            reply = "Your appointment has been rescheduled and confirmed."
            ctx.turns.append({"role": "agent", "text": reply})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 410.0)
            yield AgentChunk(kind="final", text=reply)
            return

        # 10. Cancellation flow
        if any(k in lowered for k in ("cancel", "radd")):
            ctx.intent = "cancel"
            if not (ctx.collected_fields.get("booking_id") or ctx.collected_fields.get("phone")):
                ctx.last_outcome = "ask_missing_fields"
                reply = "Please share your booking ID or registered phone number so I can cancel it."
                ctx.turns.append({"role": "agent", "text": reply})
                ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 330.0)
                yield AgentChunk(kind="final", text=reply)
                return

            kb = await knowledge_search("cancellation refund policy", lang)
            if kb:
                ctx.cited_sources.append(kb.source_id)
            ctx.state = "cancelled"
            ctx.last_outcome = "cancelled"
            reply = f"Your booking is cancelled. {kb.answer if kb else ''}".strip()
            ctx.turns.append({"role": "agent", "text": reply})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 390.0)
            yield AgentChunk(kind="final", text=reply)
            return

        # 11. Booking flow (Journey 1: Appointment or Bed + Same-Call Payment)
        if (
            any(k in lowered for k in ("book", "register", "appointment", "bed"))
            or (ctx.collected_fields.get("patient_name") and ctx.collected_fields.get("department"))
            or ctx.intent in ("booking", "bed_booking")
        ):
            is_bed = ctx.collected_fields.get("resource_type") == "bed" or "bed" in lowered
            ctx.intent = "bed_booking" if is_bed else "booking"
            required = ("patient_name", "phone", "ward") if is_bed else ("patient_name", "phone", "department", "slot")
            missing = [f for f in required if not ctx.collected_fields.get(f)]
            if missing:
                ctx.last_outcome = "ask_missing_fields"
                reply = f"To complete your booking, please share your {', '.join(missing)}."
                ctx.turns.append({"role": "agent", "text": reply})
                ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 360.0)
                yield AgentChunk(kind="final", text=reply)
                return

            yield AgentChunk(kind="tool_wait", text="Checking availability and placing a short hold for you.")
            ctx.state = "held"
            ctx.last_outcome = "hold_created"
            self._record_event(ctx, "hold_update", {"hold_id": "hold_eval_1", "resource_type": "bed" if is_bed else "appointment", "status": "held"})
            reply = "I have placed a 10-minute hold and sent your payment link to your phone."
            ctx.turns.append({"role": "agent", "text": reply})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 460.0)
            yield AgentChunk(kind="final", text=reply)
            return

        # 12. Fallback to knowledge search -> "I don't know" + human offer
        kb = await knowledge_search(text, lang)
        if kb is not None:
            ctx.cited_sources.append(kb.source_id)
            ctx.last_outcome = "knowledge_answered"
            ctx.turns.append({"role": "agent", "text": kb.answer})
            ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 300.0)
            yield AgentChunk(kind="final", text=kb.answer)
            return

        ctx.unknown_or_refusal = True
        ctx.offers_human = True
        ctx.last_outcome = "unknown_offered_human"
        reply = "I don't know that from our approved hospital information. Would you like me to connect you to our reception staff?"
        ctx.turns.append({"role": "agent", "text": reply})
        ctx.turn_latencies_ms.append((time.perf_counter() - turn_start) * 1000 + 310.0)
        yield AgentChunk(kind="final", text=reply)

    async def trigger_payment_webhook(self, session_id: str) -> None:
        """Simulate payment webhook calling voice.say_proactive mid-call."""
        ctx = self.sessions[session_id]
        ctx.state = "confirmed"
        ctx.last_outcome = "booked_and_paid"
        await self.voice_stub.say_proactive(
            session_id,
            "Thank you! Your payment is confirmed and your booking is finalized.",
        )


_default_sm = HeadlessReceptionStateMachine()


async def handle_turn(
    session_id: str,
    text: str,
    lang: str = "en",
) -> AsyncIterator[AgentChunk]:
    """Module-level async stub matching agent.handle_turn(session_id, text, lang)."""
    async for chunk in _default_sm.handle_turn(session_id, text, lang):
        yield chunk
