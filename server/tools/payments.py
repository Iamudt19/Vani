"""Signed payment webhook handler, hosted sandbox checkout, and mid-call reconciliation."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from contracts import EventBus, VoiceService
from server.db import HospitalRepository

OobSmsSender = Callable[[str, str, str], Awaitable[None]]


def sign_webhook_body(raw_body: bytes, secret: str) -> str:
    """Compute HMAC-SHA256 hex signature over raw webhook bytes."""
    return hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def verify_webhook_signature(raw_body: bytes, signature: str | None, secret: str) -> bool:
    """Constant-time verification of payment provider webhook signature."""
    if not signature:
        return False
    expected = sign_webhook_body(raw_body, secret)
    return hmac.compare_digest(expected, signature.strip().lower())


def _format_local_time(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%I:%M %p on %d %b")
    except Exception:
        return iso_str


class PaymentWebhookService:
    """Processes verified payment webhooks and pushes committed confirmations safely."""

    def __init__(
        self,
        repo: HospitalRepository,
        event_bus: EventBus,
        voice: VoiceService,
        oob_sms_sender: OobSmsSender | None = None,
    ) -> None:
        self._repo = repo
        self._bus = event_bus
        self._voice = voice
        self._oob_sms = oob_sms_sender

    async def handle_raw_webhook(
        self,
        *,
        raw_body: bytes,
        signature: str | None,
    ) -> tuple[int, dict[str, Any]]:
        """Validate HMAC signature on raw bytes, reconcile order, and notify caller safely."""
        if not verify_webhook_signature(raw_body, signature, self._repo.config.webhook_secret):
            return 401, {"ok": False, "error": "invalid_signature"}

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:
            return 400, {"ok": False, "error": "invalid_json"}

        provider_event_id = str(payload.get("event_id") or "")
        event_type = str(payload.get("event") or "payment.captured")
        order_id = str(payload.get("order_id") or "")
        amount_inr = int(payload.get("amount_inr") or 0)
        currency = str(payload.get("currency") or "INR")
        status = str(payload.get("status") or "captured")
        provider_ref = str(payload.get("provider_payment_id") or "")

        if not provider_event_id or not order_id:
            return 400, {"ok": False, "error": "missing_event_or_order_id"}

        result = self._repo.process_payment_webhook(
            provider_event_id=provider_event_id,
            event_type=event_type,
            order_id=order_id,
            amount_inr=amount_inr,
            currency=currency,
            status=status,
            provider_ref=provider_ref,
        )

        if not result.get("ok"):
            return 422, result

        # Deduplicated or out-of-order already-paid webhook -> do NOT re-announce
        if result.get("duplicate"):
            return 200, result

        session_id = str(result.get("session_id") or "")
        outcome = result.get("outcome")

        if outcome == "confirmed" and session_id:
            hold_id = str(result.get("hold_id") or "")
            res_type = str(result.get("resource_type") or "appointment")
            await self._bus.emit(session_id, "payment_event", {"status": "paid"})
            await self._bus.emit(
                session_id,
                "hold_update",
                {
                    "hold_id": hold_id,
                    "resource_type": res_type,
                    "expires_at": datetime.now(timezone.utc).isoformat(),
                    "status": "confirmed",
                },
            )
            await self._bus.emit(
                session_id,
                "audit",
                {
                    "actor": "payment_webhook",
                    "action": "booking_confirmed",
                    "detail_masked": f"order={order_id} hold={hold_id} type={res_type}",
                },
            )

            session = self._repo.get_session(session_id)
            if res_type == "appointment":
                appt_id = str(result.get("appointment_id") or "")
                when_str = _format_local_time(str(result.get("starts_at_iso") or ""))
                msg = (
                    f"Payment received! Your appointment with {result.get('doctor_name')} "
                    f"at {when_str} is now confirmed. Booking reference: {appt_id}."
                )
                self._repo.record_judge_event(
                    session_id,
                    "booking_confirmed",
                    {"booking_ref": appt_id, "order_id": order_id, "doctor": result.get("doctor_name"), "starts_at_iso": result.get("starts_at_iso")},
                )
                spoken = await self._deliver_result(session_id, session, msg)
                if spoken:
                    self._repo.mark_announced(appointment_id=appt_id)
            else:
                bed_id = str(result.get("bed_id") or "")
                msg = (
                    f"Payment received! Bed {result.get('bed_label')} in the "
                    f"{result.get('ward_type')} ward is now confirmed for your admission. Reference: {hold_id}."
                )
                self._repo.record_judge_event(
                    session_id,
                    "bed_confirmed",
                    {"booking_ref": hold_id, "order_id": order_id, "bed_id": bed_id},
                )
                await self._deliver_result(session_id, session, msg)
            return 200, result

        if outcome == "reconcile_and_refunded" and session_id:
            hold_id = str(result.get("hold_id") or "")
            case_id = str(result.get("case_id") or "")
            await self._bus.emit(session_id, "payment_event", {"status": "refunded"})
            await self._bus.emit(
                session_id,
                "hold_update",
                {
                    "hold_id": hold_id,
                    "resource_type": "appointment",
                    "expires_at": datetime.now(timezone.utc).isoformat(),
                    "status": "released",
                },
            )
            await self._bus.emit(
                session_id,
                "audit",
                {
                    "actor": "payment_webhook",
                    "action": "reconciliation_refund",
                    "detail_masked": f"case={case_id} hold={hold_id}",
                },
            )
            self._repo.record_judge_event(
                session_id,
                "reconciliation_created",
                {"case_id": case_id, "order_id": order_id, "hold_id": hold_id, "refund_status": "refunded_sandbox"},
            )
            session = self._repo.get_session(session_id)
            msg = (
                f"Payment received, booking not confirmed because the hold expired or was taken. "
                f"A refund and staff reconciliation case ({case_id}) have been initiated."
            )
            spoken = await self._deliver_result(session_id, session, msg)
            if spoken:
                self._repo.mark_announced(case_id=case_id)
            return 200, result

        if outcome == "payment_failed" and session_id:
            await self._bus.emit(session_id, "payment_event", {"status": "failed"})
            session = self._repo.get_session(session_id)
            await self._deliver_result(
                session_id,
                session,
                "Your payment did not go through, so your booking is not confirmed yet. Would you like to try the payment link again?",
            )
            return 200, result

        return 200, result

    async def _deliver_result(self, session_id: str, session: dict[str, Any], message: str) -> bool:
        """Speak into live call ONLY if active; otherwise deliver via approved SMS/notification channel."""
        spoken = False
        if session.get("active"):
            spoken = await self._voice.say_proactive(session_id, message)
        if not spoken:
            self._repo.queue_notification(session_id, "sms", message)
            if self._oob_sms is not None:
                await self._oob_sms(session_id, "VANI-HOSP", message)
        return spoken
