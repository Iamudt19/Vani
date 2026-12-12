"""Narrowly scoped, server-authorized tool registry for the hospital receptionist.

The voice model may propose typed tool names + arguments, but:
- Never has SQL, DB credentials, arbitrary edit tools, or role/ID override authority.
- Every call derives hospital_id, patient_id, verified, and staff_role strictly from
  the authenticated session row in HospitalRepository.
- Verification codes/links are dispatched ONLY via out_of_band_sender (never returned
  to the model or transcripts).
"""

from __future__ import annotations

import secrets
import time
from typing import Any, Awaitable, Callable

from contracts import EventBus, KnowledgeService
from server.db import (
    AccessDeniedError,
    AuthRequiredError,
    HospitalRepository,
    PolicyViolationError,
    ProviderOutageError,
    ResourceUnavailableError,
)
from server.safety import mask_dict

from .escalation import StaffEscalationService

OobSender = Callable[[str, str, str], Awaitable[None]]

# Strict whitelist of tools the assistant may invoke
ALLOWED_MODEL_TOOLS = frozenset(
    {
        "search_hospital_faq",
        "get_hospital_directory",
        "check_doctor_availability",
        "get_consultation_fees",
        "check_bed_availability",
        "start_verification",
        "get_my_appointments",
        "get_committed_recap",
        "get_recovery_state",
        "prepare_confirmation",
        "hold_slot",
        "hold_bed",
        "create_payment_link",
        "reschedule_appointment",
        "cancel_appointment",
        "escalate_to_staff",
    }
)

# Staff-only tools (cannot be invoked by public or patient sessions)
ALLOWED_STAFF_TOOLS = frozenset({"staff_override_bed_hold"})


class ScopedToolRegistry:
    """Executes strictly typed hospital tools with session-derived authorization & audit events."""

    def __init__(
        self,
        *,
        repo: HospitalRepository,
        knowledge: KnowledgeService,
        event_bus: EventBus,
        escalation: StaffEscalationService,
        oob_sender: OobSender | None = None,
    ) -> None:
        self.repo = repo
        self.knowledge = knowledge
        self.event_bus = event_bus
        self.escalation = escalation
        self._oob_sender = oob_sender

    def set_oob_sender(self, sender: OobSender | None) -> None:
        self._oob_sender = sender

    async def call_tool(
        self,
        session_id: str,
        tool_name: str,
        args: dict[str, Any] | None = None,
        *,
        allow_staff: bool = False,
    ) -> dict[str, Any]:
        """Dispatch an allowed tool with strict session authorization and masked tool_call telemetry."""
        params = dict(args or {})
        t0 = time.perf_counter()
        ok = True
        result: dict[str, Any]
        try:
            if tool_name in ALLOWED_STAFF_TOOLS:
                if not allow_staff:
                    raise AccessDeniedError("Staff tools require an authenticated staff endpoint.")
            elif tool_name not in ALLOWED_MODEL_TOOLS:
                raise AccessDeniedError(f"Tool '{tool_name}' is not permitted.")

            result = await self._dispatch(session_id, tool_name, params)
        except (AuthRequiredError, AccessDeniedError, PolicyViolationError, ResourceUnavailableError, ProviderOutageError) as exc:
            ok = False
            result = {"ok": False, "error_type": type(exc).__name__, "error": str(exc)}
        except Exception as exc:
            ok = False
            result = {"ok": False, "error_type": "ToolError", "error": str(exc)}

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        await self.event_bus.emit(
            session_id,
            "tool_call",
            {
                "name": tool_name,
                "args_masked": mask_dict(params),
                "result_masked": mask_dict(result),
                "ms": elapsed_ms,
                "ok": ok,
            },
        )
        return result

    async def _dispatch(self, session_id: str, tool_name: str, params: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "search_hospital_faq":
            res = await self.knowledge.search(str(params.get("query", "")), str(params.get("lang", "en")))
            if res is None:
                return {"ok": True, "found": False, "answer": ""}
            return {"ok": True, "found": True, "answer": res.answer, "source_id": res.source_id, "confidence": res.confidence}

        if tool_name == "get_hospital_directory":
            directory = self.repo.get_hospital_directory(session_id)
            return {"ok": True, **directory}

        if tool_name == "check_doctor_availability":
            slots = self.repo.query_doctor_availability(
                session_id,
                doctor_name=params.get("doctor_name"),
                department=params.get("department"),
                weekday_hint=params.get("weekday_hint"),
                time_window=params.get("time_window"),
            )
            return {"ok": True, "slots": slots}

        if tool_name == "get_consultation_fees":
            fees = self.repo.get_doctor_fees(
                session_id,
                doctor_name=params.get("doctor_name"),
            )
            return {"ok": True, "fees": fees}

        if tool_name == "check_bed_availability":
            info = self.repo.query_bed_availability(session_id, ward_type=params.get("ward_type"))
            return {"ok": True, **info}

        if tool_name == "start_verification":
            chal = self.repo.start_patient_verification(
                session_id,
                phone=str(params.get("phone", "")),
                full_name=params.get("full_name"),
                dob=params.get("dob"),
                preferred_lang=str(params.get("preferred_lang", "en")),
            )
            # Deliver OTP and secure link strictly out-of-band (never in transcript/LLM response!)
            if self._oob_sender is not None:
                sms_text = (
                    f"Cassette Hospital verification code: {chal['otp_for_oob_delivery']} "
                    f"(enter on keypad or open {chal['verify_url']}). Never read aloud."
                )
                await self._oob_sender(session_id, "VANI-AUTH", sms_text)
            return {
                "ok": True,
                "challenge_id": chal["challenge_id"],
                "phone_masked": chal["phone_masked"],
                "is_new_patient": chal["is_new_patient"],
                "delivery": "sent_to_phone_panel_oob",
            }

        if tool_name == "get_my_appointments":
            appts = self.repo.get_patient_appointments(session_id)
            return {"ok": True, "appointments": appts}

        if tool_name == "get_committed_recap":
            recap = self.repo.get_committed_recap(session_id)
            return {"ok": True, **recap}

        if tool_name == "get_recovery_state":
            rec = self.repo.get_recovery_state(session_id)
            return {"ok": True, **rec}

        if tool_name == "prepare_confirmation":
            action = str(params.get("action", ""))
            resource_id = str(params.get("resource_id", ""))
            amount_inr = int(params.get("amount_inr", 0))
            summary = str(params.get("summary", ""))
            token = secrets.token_hex(6)
            self.repo.update_session(
                session_id,
                pending_action={
                    "token": token,
                    "action": action,
                    "resource_id": resource_id,
                    "amount_inr": amount_inr,
                    "summary": summary,
                    "confirmed": False,
                },
            )
            self.repo.record_judge_event(
                session_id,
                "confirmation_proposed",
                {"action": action, "resource_id": resource_id, "summary": summary, "amount_inr": amount_inr},
            )
            return {"ok": True, "confirmation_token": token, "summary": summary}

        if tool_name == "hold_slot":
            self._assert_confirmed(session_id, "hold_slot", str(params.get("slot_id", "")), str(params.get("confirmation_token", "")))
            hold = self.repo.claim_slot_hold(session_id, str(params["slot_id"]))
            self.repo.record_judge_event(
                session_id,
                "hold_claimed",
                {"hold_id": hold["hold_id"], "slot_id": hold["resource_id"], "doctor": hold["doctor_name"], "starts_at_iso": hold["starts_at_iso"]},
            )
            await self.event_bus.emit(
                session_id,
                "hold_update",
                {
                    "hold_id": hold["hold_id"],
                    "resource_type": "appointment",
                    "expires_at": hold["expires_at"],
                    "status": "held",
                },
            )
            return {"ok": True, **hold}

        if tool_name == "hold_bed":
            self._assert_confirmed(session_id, "hold_bed", str(params.get("bed_id", "")), str(params.get("confirmation_token", "")))
            hold = self.repo.claim_bed_hold(session_id, str(params["bed_id"]))
            await self.event_bus.emit(
                session_id,
                "hold_update",
                {
                    "hold_id": hold["hold_id"],
                    "resource_type": "bed",
                    "expires_at": hold["expires_at"],
                    "status": "held",
                },
            )
            return {"ok": True, **hold}

        if tool_name == "create_payment_link":
            order = self.repo.create_payment_order(session_id, str(params["hold_id"]))
            if order.get("payment_required"):
                await self.event_bus.emit(session_id, "payment_event", {"status": "link_sent"})
                if self._oob_sender is not None:
                    await self._oob_sender(
                        session_id,
                        "VANI-PAY",
                        f"Complete payment of INR {order['amount_inr']} here: {order['checkout_url']} (Order: {order['order_id']})",
                    )
            else:
                await self.event_bus.emit(
                    session_id,
                    "hold_update",
                    {
                        "hold_id": str(params["hold_id"]),
                        "resource_type": str(order.get("resource_type", "appointment")),
                        "expires_at": "",
                        "status": "confirmed",
                    },
                )
            return {"ok": True, **order}

        if tool_name == "reschedule_appointment":
            appt_id = str(params["appointment_id"])
            new_slot_id = str(params["new_slot_id"])
            self._assert_confirmed(session_id, "reschedule_appointment", new_slot_id, str(params.get("confirmation_token", "")))
            res = self.repo.reschedule_appointment(session_id, appt_id, new_slot_id)
            if self._oob_sender is not None:
                await self._oob_sender(
                    session_id,
                    "VANI-HOSP",
                    f"Rescheduled appointment {appt_id}: {res.get('doctor_name', 'Doctor')} at {res.get('starts_at_iso', '')}.",
                )
            return {"ok": True, **res}

        if tool_name == "cancel_appointment":
            appt_id = str(params["appointment_id"])
            self._assert_confirmed(session_id, "cancel_appointment", appt_id, str(params.get("confirmation_token", "")))
            res = self.repo.cancel_appointment(session_id, appt_id, str(params.get("reason", "")))
            return {"ok": True, **res}

        if tool_name == "escalate_to_staff":
            pkt = await self.escalation.escalate_to_staff(
                session_id=session_id,
                reason=str(params.get("reason", "caller_requested_human")),
                urgency=str(params.get("urgency", "urgent")),
                summary=str(params.get("summary", "Caller escalated to hospital staff.")),
                collected_fields=dict(params.get("collected_fields") or {}),
                last_5_turns=list(params.get("last_5_turns") or []),
            )
            return {
                "ok": True,
                "handoff_id": pkt.handoff_id,
                "status": pkt.status,
                "queue": pkt.queue,
                "assigned_owner": pkt.assigned_owner,
                "staff_id": pkt.staff_id,
                "caller_notified_text": pkt.caller_notified_text,
            }

        if tool_name == "staff_override_bed_hold":
            res = self.repo.staff_override_bed(session_id, str(params["hold_id"]), str(params.get("reason", "")))
            await self.event_bus.emit(
                session_id,
                "hold_update",
                {
                    "hold_id": str(params["hold_id"]),
                    "resource_type": "bed",
                    "expires_at": "",
                    "status": "overridden",
                },
            )
            return {"ok": True, **res}

        raise AccessDeniedError(f"Unknown tool {tool_name}")

    def _assert_confirmed(self, session_id: str, action: str, resource_id: str, token: str) -> None:
        session = self.repo.get_session(session_id)
        pending = session.get("pending_action") or {}
        if (
            not pending.get("confirmed")
            or pending.get("action") != action
            or pending.get("resource_id") != resource_id
            or pending.get("token") != token
        ):
            raise PolicyViolationError("Caller confirmation is required for the exact action and details before proceeding.")
