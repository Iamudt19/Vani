from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from server.db.models import AdmissionOrder, Appointment, Patient, SessionRecord, Slot
from server.db.repository import DatabaseRepository


@dataclass
class SessionPrefetchCache:
    """In-memory prefetched patient context populated in parallel after verification."""

    patient: Patient | None = None
    appointments: list[Appointment] = field(default_factory=list)
    candidate_slots: list[Slot] = field(default_factory=list)
    admission_orders: list[AdmissionOrder] = field(default_factory=list)


async def prefetch_post_verification(
    repo: DatabaseRepository,
    session: SessionRecord,
) -> SessionPrefetchCache:
    """Pre-fetch patient record, upcoming appointments, slots, and admission orders in parallel."""
    if not session.verified or not session.patient_id:
        return SessionPrefetchCache()

    patient, appointments, candidate_slots, admission_orders = await asyncio.gather(
        repo.get_patient_by_id(session.patient_id),
        repo.list_appointments(session.patient_id, status="confirmed"),
        repo.check_doctor_availability(only_available=True),
        repo.get_active_admission_orders(session.patient_id),
    )
    return SessionPrefetchCache(
        patient=patient,
        appointments=appointments,
        candidate_slots=candidate_slots[:8],
        admission_orders=admission_orders,
    )


def build_short_system_prompt(
    session: SessionRecord,
    cache: SessionPrefetchCache | None = None,
) -> str:
    """Build a short state-scoped system prompt (never dumps full DB or raw PII)."""
    stashed_hint = (
        f" stashed_task={session.stashed_tasks[-1]['intent']}"
        if session.stashed_tasks
        else ""
    )
    patient_hint = ""
    if cache and cache.patient and session.verified:
        patient_hint = (
            f" patient={cache.patient.full_name} "
            f"upcoming_apts={len(cache.appointments)} "
            f"admission_orders={len(cache.admission_orders)}"
        )

    return (
        "You are Vani, voice-first receptionist for Cassette Memorial Hospital. "
        "Keep replies under 2 short spoken sentences. Match caller language (EN or Hindi-English). "
        "Never give medical diagnosis or medication advice. Never speak OTP codes. "
        f"state={session.state} verified={session.verified}{stashed_hint}{patient_hint}"
    )
