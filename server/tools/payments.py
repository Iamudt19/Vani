from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
from typing import Any, Awaitable, Callable
import urllib.request
import uuid

from server.agent.stubs.contracts import EventBus, VoiceService
from server.db.config import BackendSettings
from server.db.models import ResourceType
from server.db.repository import DatabaseRepository

from .guardrails import require_verified

NotificationCallback = Callable[[str, str, str], Awaitable[None]]


def verify_razorpay_signature(body_bytes: bytes, signature: str, secret: str) -> bool:
    """Verify Razorpay webhook HMAC-SHA256 signature."""
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def compute_razorpay_signature(body_bytes: bytes, secret: str) -> str:
    """Compute HMAC-SHA256 signature (used in tests and mock webhook verification)."""
    return hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()


def _create_razorpay_test_link_sync(
    *,
    key_id: str,
    key_secret: str,
    amount_inr: int,
    description: str,
    customer_name: str,
    customer_phone: str,
    customer_email: str,
    reference_id: str,
    callback_url: str,
) -> tuple[str, str]:
    payload = {
        "amount": amount_inr * 100,
        "currency": "INR",
        "accept_partial": False,
        "reference_id": reference_id,
        "description": description,
        "customer": {
            "name": customer_name,
            "contact": customer_phone,
            "email": customer_email or "patient@example.com",
        },
        "notify": {"sms": False, "email": False},
        "callback_url": callback_url,
        "callback_method": "get",
    }
    raw = json.dumps(payload).encode("utf-8")
    auth_token = base64.b64encode(f"{key_id}:{key_secret}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        "https://api.razorpay.com/v1/payment_links",
        data=raw,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Basic {auth_token}",
        },
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return str(data["id"]), str(data["short_url"])


async def create_payment_link(
    repo: DatabaseRepository,
    event_bus: EventBus,
    voice: VoiceService,
    settings: BackendSettings,
    *,
    session_id: str,
    hold_id: str,
    resource_type: ResourceType,
    on_mock_notification: NotificationCallback | None = None,
) -> dict[str, Any]:
    """Create a Razorpay TEST (or mock) payment link based on hospital payment_mode."""
    session = await require_verified(repo, event_bus, session_id, "create_payment_link")
    hold = await repo.get_hold(hold_id)
    if hold is None:
        return {"ok": False, "error": "hold_not_found"}
    if hold.status != "held":
        return {"ok": False, "error": f"hold_not_active:{hold.status}"}

    patient = await repo.get_patient_by_id(session.patient_id or "")
    custom_fee: int | None = None
    if resource_type == "slot":
        slot = await repo.get_slot(hold.resource_id)
        custom_fee = slot.fee_inr if slot else None

    config = settings.hospital
    amount_inr = config.amount_for_resource(resource_type, custom_fee=custom_fee)

    # payment_mode == "none" confirms immediately without payment link
    if config.payment_mode == "none" or amount_inr == 0:
        payment = await repo.create_payment_record(
            hold_id=hold_id,
            session_id=session_id,
            patient_id=session.patient_id or "",
            resource_type=resource_type,
            amount_inr=0,
            mode=config.payment_mode,
            payment_link_id="no_payment_required",
            payment_link_url="",
        )
        confirmed = await confirm_payment_transaction(
            repo,
            event_bus,
            voice,
            session_id=session_id,
            hold_id=hold_id,
            payment_id=payment.id,
            provider_payment_id="waived_no_payment",
        )
        return {
            "ok": True,
            "payment_mode": "none",
            "amount_inr": 0,
            "confirmed_immediately": True,
            "appointment_id": confirmed["appointment_id"],
        }

    link_id = f"plink_{uuid.uuid4().hex[:10]}"
    link_url = f"{settings.public_base_url.rstrip('/')}/pay/mock/{link_id}"
    if (
        settings.razorpay_mode == "test"
        and settings.razorpay_key_id
        and settings.razorpay_key_secret
        and patient is not None
    ):
        try:
            link_id, link_url = await asyncio.to_thread(
                _create_razorpay_test_link_sync,
                key_id=settings.razorpay_key_id,
                key_secret=settings.razorpay_key_secret,
                amount_inr=amount_inr,
                description=f"{config.hospital_name} {resource_type} booking",
                customer_name=patient.full_name,
                customer_phone=patient.phone,
                customer_email=patient.email,
                reference_id=hold.id,
                callback_url=f"{settings.public_base_url.rstrip('/')}/webhooks/simulate-payment?session_id={session_id}&hold_id={hold.id}",
            )
        except Exception:
            # Graceful fallback to mock link if external Razorpay TEST API is unreachable
            pass

    payment = await repo.create_payment_record(
        hold_id=hold_id,
        session_id=session_id,
        patient_id=session.patient_id or "",
        resource_type=resource_type,
        amount_inr=amount_inr,
        mode=config.payment_mode,
        payment_link_id=link_id,
        payment_link_url=link_url,
    )

    msg_body = (
        f"{config.hospital_name}: Complete your {config.payment_mode} payment of Rs. {amount_inr} "
        f"for your {resource_type} hold ({hold.id}) here: {link_url}"
    )
    if patient is not None:
        await repo.add_mock_message(session_id, "whatsapp", patient.phone, msg_body)
        if patient.email:
            await repo.add_mock_message(session_id, "email", patient.email, msg_body)
    if on_mock_notification is not None:
        await on_mock_notification(session_id, "VANI-PAY", msg_body)

    await event_bus.emit(session_id, "payment_event", {"status": "pending"})
    await repo.add_audit(
        session_id,
        "payments",
        "payment_link_created",
        {"payment_id": payment.id, "hold_id": hold_id, "amount_inr": amount_inr, "mode": config.payment_mode},
    )
    return {
        "ok": True,
        "payment_id": payment.id,
        "payment_link_id": link_id,
        "payment_link_url": link_url,
        "amount_inr": amount_inr,
        "payment_mode": config.payment_mode,
        "channels_sent": ["whatsapp", "email"],
    }


async def confirm_payment_transaction(
    repo: DatabaseRepository,
    event_bus: EventBus,
    voice: VoiceService,
    *,
    session_id: str | None = None,
    hold_id: str | None = None,
    payment_id: str | None = None,
    payment_link_id: str | None = None,
    provider_payment_id: str = "pay_sim_001",
    source: str = "webhook",
) -> dict[str, Any]:
    """Shared confirmation handler used by both Razorpay webhook and Simulate Payment endpoint."""
    hold, appointment, payment = await repo.confirm_payment_atomic(
        session_id=session_id,
        hold_id=hold_id,
        payment_id=payment_id,
        payment_link_id=payment_link_id,
        provider_payment_id=provider_payment_id,
    )
    resolved_session_id = hold.session_id
    expires_iso = datetime.fromtimestamp(hold.expires_at, tz=timezone.utc).isoformat()

    await event_bus.emit(resolved_session_id, "payment_event", {"status": "paid"})
    await event_bus.emit(
        resolved_session_id,
        "hold_update",
        {
            "hold_id": hold.id,
            "resource_type": hold.resource_type,
            "expires_at": expires_iso,
            "status": "confirmed",
        },
    )

    session = await repo.get_session(resolved_session_id)
    if session is not None and session.state != "CONFIRMED":
        prev_state = session.state
        session.state = "CONFIRMED"
        session.collected_fields["appointment_id"] = appointment.id
        await repo.save_session(session)
        await event_bus.emit(
            resolved_session_id,
            "state_change",
            {"from": prev_state, "to": "CONFIRMED", "reason": f"payment_confirmed_{source}"},
        )

    if hold.resource_type == "bed":
        bed = await repo.get_bed(hold.resource_id)
        bed_label = f"{bed.ward_name} ({bed.bed_number})" if bed else hold.resource_id
        await repo.add_audit(
            resolved_session_id,
            "system",
            "bed_confirmed_staff_alert",
            {"hold_id": hold.id, "bed_id": hold.resource_id, "appointment_id": appointment.id},
        )
        await event_bus.emit(
            resolved_session_id,
            "audit",
            {
                "actor": "system",
                "action": "bed_confirmed_staff_alert",
                "detail_masked": f"STAFF ALERT: Bed {bed_label} confirmed (hold {hold.id}). Dashboard override available.",
            },
        )
        proactive_text = f"Payment received, your bed is confirmed in {bed_label}. Our admissions team has been notified."
    else:
        slot = await repo.get_slot(hold.resource_id)
        when_label = (
            f"{slot.doctor_name} on {slot.slot_date} at {slot.start_time}"
            if slot
            else appointment.scheduled_at
        )
        proactive_text = f"Payment received, your appointment is confirmed with {when_label}."

    await repo.add_audit(
        resolved_session_id,
        "payments",
        "payment_confirmed",
        {
            "hold_id": hold.id,
            "appointment_id": appointment.id,
            "payment_id": payment.id if payment else "",
            "source": source,
        },
    )
    await voice.say_proactive(resolved_session_id, proactive_text)

    return {
        "ok": True,
        "session_id": resolved_session_id,
        "hold_id": hold.id,
        "appointment_id": appointment.id,
        "resource_type": hold.resource_type,
        "status": "confirmed",
        "proactive_text": proactive_text,
    }
