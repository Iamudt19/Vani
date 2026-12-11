"""PII masking helpers for logs, HandoffPackets, and WebSocket events.

Enforces masking of phone numbers, dates of birth, government/patient IDs, and OTPs.
"""

from __future__ import annotations

import re
from typing import Any

SENSITIVE_FIELD_KEYS = frozenset(
    {
        "phone",
        "phone_number",
        "mobile",
        "contact",
        "dob",
        "date_of_birth",
        "birth_date",
        "aadhaar",
        "pan",
        "gov_id",
        "government_id",
        "id_number",
        "patient_id",
        "mrn",
        "otp",
        "pin",
    }
)

_PHONE_RE = re.compile(r"(?<!\w)(\+?\d{1,3}[\s-]?)?(?:\d[\s-]?){9,12}\d(?!\w)")
_AADHAAR_RE = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_DOB_RE = re.compile(r"\b(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\b")
_OTP_RE = re.compile(r"(?i)\b(otp|code|pin)\s*(?:is|:|=)?\s*(\d{4,8})\b")


def mask_scalar(value: str) -> str:
    """Mask an entire sensitive field value while keeping at most the last 4 characters."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 4:
        return "*" * len(cleaned)
    return f"{'*' * (len(cleaned) - 4)}{cleaned[-4:]}"


def mask_text(text: str) -> str:
    """Mask inline phone numbers, DOBs, Aadhaar/PAN IDs, and OTPs inside free text."""
    if not text:
        return text

    masked = _OTP_RE.sub(lambda m: f"{m.group(1)} ****", text)
    masked = _AADHAAR_RE.sub(lambda m: f"********{re.sub(r'[^0-9]', '', m.group(0))[-4:]}", masked)
    masked = _PAN_RE.sub("*****XXXX", masked)
    masked = _DOB_RE.sub("**/**/****", masked)

    def _mask_phone(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        if len(digits) < 10:
            return match.group(0)
        return f"******{digits[-4:]}"

    return _PHONE_RE.sub(_mask_phone, masked)


def mask_dict(data: dict[str, Any]) -> dict[str, Any]:
    """Recursively mask sensitive keys and inline PII in a dictionary."""
    result: dict[str, Any] = {}
    for key, val in data.items():
        lower_key = key.lower()
        if isinstance(val, dict):
            result[key] = mask_dict(val)
        elif isinstance(val, list):
            result[key] = [
                mask_dict(item)
                if isinstance(item, dict)
                else (mask_scalar(str(item)) if lower_key in SENSITIVE_FIELD_KEYS else mask_text(str(item)))
                for item in val
            ]
        elif val is None:
            result[key] = None
        elif lower_key in SENSITIVE_FIELD_KEYS:
            result[key] = mask_scalar(str(val))
        elif isinstance(val, str):
            result[key] = mask_text(val)
        else:
            result[key] = val
    return result


def mask_turns(turns: list[dict[str, str]], limit: int = 5) -> list[dict[str, str]]:
    """Mask PII in the last N conversation turns."""
    recent = turns[-limit:] if limit > 0 else turns
    return [
        {
            "role": str(turn.get("role", "unknown")),
            "text": mask_text(str(turn.get("text", ""))),
        }
        for turn in recent
    ]
