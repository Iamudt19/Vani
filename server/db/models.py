from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

ResourceType = Literal["slot", "bed"]


@dataclass
class Patient:
    id: str
    full_name: str
    phone: str
    dob: str
    email: str = ""
    preferred_lang: str = "en"
    mrn: str = ""
    is_new_registration: bool = False
    created_at: float = 0.0


@dataclass
class Department:
    id: str
    name: str
    floor: str = "1st Floor"
    description: str = ""


@dataclass
class Doctor:
    id: str
    name: str
    department_id: str
    specialization: str
    consultation_fee_inr: int = 800
    languages: tuple[str, ...] = ("en", "hi")


@dataclass
class Slot:
    id: str
    doctor_id: str
    department_id: str
    slot_date: str
    start_time: str
    end_time: str
    status: str = "available"  # available | held | booked
    doctor_name: str = ""
    department_name: str = ""
    fee_inr: int = 800


@dataclass
class Ward:
    id: str
    name: str
    ward_type: str  # general | semi_private | private | icu | nicu | isolation
    floor: str = "2nd Floor"
    daily_rate_inr: int = 4000
    human_only: bool = False


@dataclass
class Bed:
    id: str
    ward_id: str
    bed_number: str
    ward_type: str
    status: str = "available"  # available | held | occupied
    ward_name: str = ""
    daily_rate_inr: int = 4000
    human_only: bool = False


@dataclass
class AdmissionOrder:
    id: str
    patient_id: str
    doctor_id: str
    procedure_name: str
    recommended_ward_type: str
    urgency: str = "planned"  # planned | urgent | emergency
    status: str = "active"  # active | used | cancelled
    created_at: float = 0.0


@dataclass
class Prescription:
    id: str
    patient_id: str
    doctor_id: str
    medication_name: str
    refill_status: str  # ready | refill_pending | out_of_stock
    refills_remaining: int = 0
    pharmacy_note: str = ""


@dataclass
class Appointment:
    id: str
    patient_id: str
    resource_type: ResourceType
    resource_id: str
    doctor_id: str | None = None
    department_id: str | None = None
    scheduled_at: str = ""
    status: str = "confirmed"  # confirmed | rescheduled | cancelled
    notes: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class Hold:
    id: str
    session_id: str
    patient_id: str
    resource_type: ResourceType
    resource_id: str
    status: str = "held"  # held | confirmed | expired | cancelled | overridden
    expires_at: float = 0.0
    created_at: float = 0.0


@dataclass
class Payment:
    id: str
    hold_id: str
    session_id: str
    patient_id: str
    resource_type: ResourceType
    amount_inr: int
    mode: str  # deposit | full | none
    status: str = "pending"  # pending | paid | failed
    payment_link_id: str = ""
    payment_link_url: str = ""
    provider_payment_id: str = ""
    created_at: float = 0.0
    paid_at: float | None = None


@dataclass
class SessionRecord:
    session_id: str
    state: str = "GREETING"
    lang: str = "en"
    patient_id: str | None = None
    verified: bool = False
    dob_attempts: int = 0
    otp_attempts: int = 0
    pending_otp: str | None = None
    otp_expires_at: float | None = None
    active_hold_id: str | None = None
    collected_fields: dict[str, Any] = field(default_factory=dict)
    stashed_tasks: list[dict[str, Any]] = field(default_factory=list)
    turns: list[dict[str, str]] = field(default_factory=list)
    updated_at: float = 0.0


@dataclass
class AuditEntry:
    id: str
    session_id: str
    actor: str
    action: str
    detail_masked: str
    created_at: float = 0.0
