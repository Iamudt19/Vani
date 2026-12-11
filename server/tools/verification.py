from __future__ import annotations

import secrets
import time
from typing import Any, Awaitable, Callable

from server.agent.stubs.contracts import EventBus
from server.db.config import HospitalConfig
from server.db.masking import mask_dob, mask_phone
from server.db.repository import DatabaseRepository

from .escalation import escalate_to_staff

SmsCallback = Callable[[str, str, str], Awaitable[None]]


def _generate_otp() -> str:
    return f"{secrets.randbelow(900000) + 100000}"


async def identify_by_phone(
    repo: DatabaseRepository,
    event_bus: EventBus,
    *,
    session_id: str,
    phone: str,
) -> dict[str, Any]:
    """Identify an existing patient by phone number (still unverified)."""
    session = await repo.get_or_create_session(session_id)
    patient = await repo.find_patient_by_phone(phone)
    if patient is None:
        return {"found": False, "phone_masked": mask_phone(phone)}

    session.patient_id = patient.id
    session.collected_fields["patient_name"] = patient.full_name
    session.collected_fields["phone_masked"] = mask_phone(patient.phone)
    await repo.save_session(session)
    await repo.add_audit(
        session_id,
        "verification",
        "patient_identified",
        {"patient_id": patient.id, "phone": patient.phone},
    )
    await event_bus.emit(
        session_id,
        "audit",
        {
            "actor": "verification",
            "action": "patient_identified",
            "detail_masked": f"Matched patient {patient.full_name} ({mask_phone(patient.phone)})",
        },
    )
    return {
        "found": True,
        "patient_name": patient.full_name,
        "phone_masked": mask_phone(patient.phone),
        "is_new_registration": patient.is_new_registration,
    }


async def register_patient(
    repo: DatabaseRepository,
    event_bus: EventBus,
    *,
    session_id: str,
    full_name: str,
    phone: str,
    dob: str,
    email: str = "",
    preferred_lang: str = "en",
) -> dict[str, Any]:
    """Create a provisional new patient record; session remains unverified until OTP passes."""
    session = await repo.get_or_create_session(session_id)
    patient = await repo.create_patient(
        full_name=full_name,
        phone=phone,
        dob=dob,
        email=email,
        preferred_lang=preferred_lang,
    )
    session.patient_id = patient.id
    session.verified = False
    session.collected_fields["patient_name"] = patient.full_name
    session.collected_fields["phone_masked"] = mask_phone(patient.phone)
    session.collected_fields["dob_masked"] = mask_dob(patient.dob)
    await repo.save_session(session)
    await repo.add_audit(
        session_id,
        "verification",
        "patient_registered_provisional",
        {"patient_id": patient.id, "phone": patient.phone, "dob": patient.dob},
    )
    await event_bus.emit(
        session_id,
        "audit",
        {
            "actor": "verification",
            "action": "patient_registered_provisional",
            "detail_masked": f"Provisional registration for {patient.full_name} ({mask_phone(patient.phone)})",
        },
    )
    return {
        "ok": True,
        "patient_id_masked": mask_phone(patient.phone),
        "patient_name": patient.full_name,
        "verified": False,
    }


async def verify_dob(
    repo: DatabaseRepository,
    event_bus: EventBus,
    config: HospitalConfig,
    *,
    session_id: str,
    dob: str,
) -> dict[str, Any]:
    """Verify patient DOB; escalates after config.dob_max_attempts (3) mismatches."""
    session = await repo.get_or_create_session(session_id)
    if not session.patient_id:
        return {"ok": False, "error": "patient_not_identified"}
    patient = await repo.get_patient_by_id(session.patient_id)
    if patient is None:
        return {"ok": False, "error": "patient_not_found"}

    normalized_input = dob.strip().replace("/", "-")
    if normalized_input == patient.dob:
        session.collected_fields["dob_verified"] = True
        await repo.save_session(session)
        await repo.add_audit(session_id, "verification", "dob_verified", {"dob": dob})
        return {"ok": True, "dob_verified": True}

    session.dob_attempts += 1
    await repo.save_session(session)
    remaining = max(0, config.dob_max_attempts - session.dob_attempts)
    await repo.add_audit(
        session_id,
        "verification",
        "dob_mismatch",
        {"attempts": session.dob_attempts, "remaining": remaining},
    )
    if session.dob_attempts >= config.dob_max_attempts:
        packet = await escalate_to_staff(
            repo,
            event_bus,
            session_id=session_id,
            reason="dob_verification_failed_max_attempts",
            urgency="normal",
            summary="Caller exceeded maximum DOB verification attempts (3).",
            collected_fields=session.collected_fields,
        )
        return {"ok": False, "escalated": True, "handoff_id": packet.handoff_id, "attempts_remaining": 0}

    return {"ok": False, "escalated": False, "attempts_remaining": remaining}


async def send_otp(
    repo: DatabaseRepository,
    event_bus: EventBus,
    config: HospitalConfig,
    *,
    session_id: str,
    on_mock_sms: SmsCallback | None = None,
    fixed_otp: str | None = None,
) -> dict[str, Any]:
    """Generate OTP and deliver via mock SMS panel ONLY. Never include OTP in agent speech."""
    session = await repo.get_or_create_session(session_id)
    if not session.patient_id:
        return {"ok": False, "error": "patient_not_identified"}
    patient = await repo.get_patient_by_id(session.patient_id)
    if patient is None:
        return {"ok": False, "error": "patient_not_found"}

    otp_code = fixed_otp or _generate_otp()
    session.pending_otp = otp_code
    session.otp_expires_at = time.time() + config.otp_ttl_seconds
    await repo.save_session(session)

    sms_body = f"Your {config.hospital_name} verification OTP is {otp_code}. Valid for 5 minutes. Do not share."
    await repo.add_mock_message(session_id, "sms", patient.phone, sms_body)
    if on_mock_sms is not None:
        await on_mock_sms(session_id, "VANI-HOSP", sms_body)

    await repo.add_audit(
        session_id,
        "verification",
        "otp_sent",
        {"phone": patient.phone, "ttl_sec": config.otp_ttl_seconds},
    )
    await event_bus.emit(
        session_id,
        "audit",
        {
            "actor": "verification",
            "action": "otp_sent",
            "detail_masked": f"OTP sent via SMS to {mask_phone(patient.phone)}",
        },
    )
    # Intentionally omit otp_code from return payload so the LLM/agent cannot accidentally speak it.
    return {
        "ok": True,
        "sent_to_masked": mask_phone(patient.phone),
        "expires_in_seconds": config.otp_ttl_seconds,
    }


async def verify_otp(
    repo: DatabaseRepository,
    event_bus: EventBus,
    config: HospitalConfig,
    *,
    session_id: str,
    code: str,
) -> dict[str, Any]:
    """Verify 6-digit OTP; unlocks session.verified=True or escalates after 3 failed attempts."""
    session = await repo.get_or_create_session(session_id)
    cleaned = "".join(ch for ch in (code or "") if ch.isdigit())
    now = time.time()

    if not session.pending_otp:
        return {"ok": False, "error": "no_otp_pending"}
    if session.otp_expires_at and now > session.otp_expires_at:
        return {"ok": False, "error": "otp_expired"}

    if cleaned == session.pending_otp:
        session.verified = True
        session.pending_otp = None
        session.otp_expires_at = None
        session.collected_fields["otp_verified"] = True
        await repo.save_session(session)
        await repo.add_audit(session_id, "verification", "otp_verified", {"verified": True})
        await event_bus.emit(
            session_id,
            "audit",
            {
                "actor": "verification",
                "action": "otp_verified",
                "detail_masked": "Caller identity verified via OTP.",
            },
        )
        return {"ok": True, "verified": True}

    session.otp_attempts += 1
    await repo.save_session(session)
    remaining = max(0, config.otp_max_attempts - session.otp_attempts)
    await repo.add_audit(
        session_id,
        "verification",
        "otp_mismatch",
        {"attempts": session.otp_attempts, "remaining": remaining},
    )
    if session.otp_attempts >= config.otp_max_attempts:
        packet = await escalate_to_staff(
            repo,
            event_bus,
            session_id=session_id,
            reason="otp_verification_failed_max_attempts",
            urgency="normal",
            summary="Caller exceeded maximum OTP verification attempts (3).",
            collected_fields=session.collected_fields,
        )
        return {"ok": False, "escalated": True, "handoff_id": packet.handoff_id, "attempts_remaining": 0}

    return {"ok": False, "escalated": False, "attempts_remaining": remaining}
