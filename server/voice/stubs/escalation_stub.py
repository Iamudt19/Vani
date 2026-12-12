"""Mock escalate_to_staff and PII-masking utilities consumed by /server/voice."""

from __future__ import annotations

import re
import time
import uuid
from typing import Any

from .types import HandoffPacket

_SENSITIVE_KEYS = frozenset(
    {"phone", "mobile", "dob", "date_of_birth", "aadhaar", "pan", "patient_id", "otp"}
)
_PHONE_RE = re.compile(r"\b(?:\+?\d[\d\s\-]{7,}\d)\b")
_DOB_RE = re.compile(r"\b\d{2,4}[/-]\d{1,2}[/-]\d{2,4}\b")


def mask_pii_text(value: str) -> str:
    """Mask phone-like numbers and date-of-birth strings in free text."""
    masked = _PHONE_RE.sub(lambda m: "***" + m.group(0)[-2:], value)
    masked = _DOB_RE.sub("****-**-**", masked)
    return masked


def mask_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow-masked copy of collected fields for logs/events."""
    masked: dict[str, Any] = {}
    for key, val in data.items():
        if key.lower() in _SENSITIVE_KEYS:
            text = str(val)
            masked[key] = f"***{text[-2:]}" if len(text) > 2 else "***"
        elif isinstance(val, str):
            masked[key] = mask_pii_text(val)
        elif isinstance(val, dict):
            masked[key] = mask_fields(val)
        else:
            masked[key] = val
    return masked


class StubStaffEscalator:
    """In-memory mock implementing StaffEscalator."""

    def __init__(self) -> None:
        self.packets: list[HandoffPacket] = []

    async def escalate_to_staff(
        self,
        session_id: str,
        reason: str,
        urgency: str,
        summary: str,
        collected_fields: dict[str, Any],
    ) -> HandoffPacket:
        packet = HandoffPacket(
            handoff_id=f"hoff_{uuid.uuid4().hex[:10]}",
            session_id=session_id,
            reason=reason,
            urgency=urgency,
            summary=mask_pii_text(summary),
            collected_fields=mask_fields(collected_fields),
            created_ts=time.time(),
        )
        self.packets.append(packet)
        return packet


_DEFAULT_ESCALATOR = StubStaffEscalator()


async def escalate_to_staff(
    session_id: str,
    reason: str,
    urgency: str,
    summary: str,
    collected_fields: dict[str, Any],
) -> HandoffPacket:
    """Module-level convenience matching `escalate_to_staff` contract."""
    return await _DEFAULT_ESCALATOR.escalate_to_staff(
        session_id=session_id,
        reason=reason,
        urgency=urgency,
        summary=summary,
        collected_fields=collected_fields,
    )
