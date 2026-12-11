from __future__ import annotations

from typing import Any

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "check_doctor_availability",
        "description": "Search available OPD appointment slots by department, doctor name, or date (YYYY-MM-DD).",
        "requires_verification": False,
        "parameters": {
            "type": "object",
            "properties": {
                "department": {"type": "string", "description": "Department name, e.g. Cardiology, General Medicine, Pediatrics, Orthopedics."},
                "doctor_name": {"type": "string", "description": "Optional doctor name filter."},
                "date": {"type": "string", "description": "Optional date filter in YYYY-MM-DD format."},
                "time_window": {"type": "string", "enum": ["morning", "afternoon", "evening", "any"]},
            },
            "required": [],
        },
    },
    {
        "name": "check_bed_availability",
        "description": "Check available inpatient beds by ward type. AI only returns general, semi_private, or private wards; ICU/NICU/isolation require staff.",
        "requires_verification": False,
        "parameters": {
            "type": "object",
            "properties": {
                "ward_type": {
                    "type": "string",
                    "enum": ["general", "semi_private", "private", "icu", "nicu", "isolation"],
                    "description": "Requested ward category.",
                },
                "date": {"type": "string", "description": "Planned admission date in YYYY-MM-DD."},
            },
            "required": [],
        },
    },
    {
        "name": "hold_slot",
        "description": "Place a 12-minute hold on an available doctor slot. Requires verified session.",
        "requires_verification": True,
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "slot_id": {"type": "string", "description": "Target slot ID from check_doctor_availability."},
            },
            "required": ["session_id", "slot_id"],
        },
    },
    {
        "name": "hold_bed",
        "description": "Place a 12-minute hold on an available non-ICU bed. Requires verified session, active admission order on file, and non-urgent status.",
        "requires_verification": True,
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "bed_id": {"type": "string", "description": "Target bed ID from check_bed_availability."},
                "urgency": {"type": "string", "enum": ["planned", "urgent", "emergency"], "default": "planned"},
            },
            "required": ["session_id", "bed_id"],
        },
    },
    {
        "name": "create_payment_link",
        "description": "Create a payment link for a held slot or bed according to hospital payment_mode (deposit/full/none) and send via email + mock WhatsApp.",
        "requires_verification": True,
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "hold_id": {"type": "string"},
                "resource_type": {"type": "string", "enum": ["slot", "bed"]},
            },
            "required": ["session_id", "hold_id", "resource_type"],
        },
    },
    {
        "name": "reschedule_appointment",
        "description": "Reschedule an existing appointment to a new available slot. Requires verified session.",
        "requires_verification": True,
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "appointment_id": {"type": "string"},
                "new_slot_id": {"type": "string"},
            },
            "required": ["session_id", "appointment_id", "new_slot_id"],
        },
    },
    {
        "name": "cancel_appointment",
        "description": "Cancel an existing confirmed appointment and release the slot. Requires verified session.",
        "requires_verification": True,
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "appointment_id": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["session_id", "appointment_id"],
        },
    },
    {
        "name": "check_pharmacy",
        "description": "Check prescription refill and stock status only (no dosage or medical advice). Requires verified session.",
        "requires_verification": True,
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "prescription_id": {"type": "string"},
                "medication_name": {"type": "string"},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "escalate_to_staff",
        "description": "Escalate the call to hospital staff with a masked HandoffPacket and last 5 turns.",
        "requires_verification": False,
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "reason": {"type": "string"},
                "urgency": {"type": "string", "enum": ["emergency", "urgent", "normal"]},
                "summary": {"type": "string"},
                "collected_fields": {"type": "object"},
            },
            "required": ["session_id", "reason", "urgency", "summary"],
        },
    },
]


def get_tool_schemas(*, include_internal: bool = False) -> list[dict[str, Any]]:
    """Return published JSON schemas for all tools."""
    if not include_internal:
        return [dict(s) for s in TOOL_SCHEMAS]
    internal = [
        {
            "name": "register_patient",
            "description": "Create a provisional patient profile for a new caller prior to OTP verification.",
            "requires_verification": False,
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "full_name": {"type": "string"},
                    "phone": {"type": "string"},
                    "dob": {"type": "string"},
                    "email": {"type": "string"},
                    "preferred_lang": {"type": "string"},
                },
                "required": ["session_id", "full_name", "phone", "dob"],
            },
        },
        {
            "name": "verify_dob",
            "description": "Verify caller's date of birth (YYYY-MM-DD). Escalates after 3 failed attempts.",
            "requires_verification": False,
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "dob": {"type": "string"},
                },
                "required": ["session_id", "dob"],
            },
        },
        {
            "name": "verify_otp",
            "description": "Verify 6-digit OTP sent to caller's registered phone. Escalates after 3 failed attempts.",
            "requires_verification": False,
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string"},
                    "code": {"type": "string"},
                },
                "required": ["session_id", "code"],
            },
        },
    ]
    return [dict(s) for s in TOOL_SCHEMAS] + internal
