from __future__ import annotations

import re
from typing import Any

_PHONE_RE = re.compile(r"(?:\+?91[-\s]?)?\b([6-9]\d{5})(\d{4})\b")
_DOB_ISO_RE = re.compile(r"\b(19\d{2}|20\d{2})[-/](\d{2})[-/](\d{2})\b")
_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]{1,2})[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")

_SENSITIVE_PHONE_KEYS = ("phone", "mobile", "contact", "whatsapp")
_SENSITIVE_DOB_KEYS = ("dob", "birth", "date_of_birth")
_SENSITIVE_SECRET_KEYS = ("otp", "code", "signature", "secret", "token", "password")
_SENSITIVE_ID_KEYS = ("aadhaar", "gov_id", "mrn", "patient_id", "national_id", "id_number")


def mask_phone(phone: str | None) -> str:
    if not phone:
        return ""
    digits = re.sub(r"\D", "", phone)
    if len(digits) <= 4:
        return "****"
    return ("*" * (len(digits) - 4)) + digits[-4:]


def mask_dob(dob: str | None) -> str:
    if not dob:
        return ""
    m = _DOB_ISO_RE.search(dob)
    if m:
        return f"{m.group(1)}-**-**"
    return "****-**-**"


def mask_id(value: str | None) -> str:
    if not value:
        return ""
    s = str(value).strip()
    if len(s) <= 4:
        return "****"
    return f"{s[:2]}{'*' * (len(s) - 4)}{s[-2:]}"


def mask_email(email: str | None) -> str:
    if not email or "@" not in email:
        return mask_id(email)
    local, domain = email.split("@", 1)
    prefix = local[:2] if len(local) >= 2 else local[:1]
    return f"{prefix}***@{domain}"


def mask_text(text: str) -> str:
    masked = _PHONE_RE.sub(lambda m: f"******{m.group(2)}", text)
    masked = _DOB_ISO_RE.sub(lambda m: f"{m.group(1)}-**-**", masked)
    masked = _EMAIL_RE.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", masked)
    return masked


def mask_payload(value: Any, key_hint: str = "") -> Any:
    """Recursively mask phone, DOB, OTPs, emails, and IDs for logs & events."""
    lower_key = key_hint.lower()

    if isinstance(value, dict):
        return {k: mask_payload(v, key_hint=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_payload(item, key_hint=key_hint) for item in value]
    if isinstance(value, tuple):
        return [mask_payload(item, key_hint=key_hint) for item in value]
    if value is None:
        return None

    text = str(value)
    if any(tok in lower_key for tok in _SENSITIVE_SECRET_KEYS):
        return "***REDACTED***"
    if any(tok in lower_key for tok in _SENSITIVE_PHONE_KEYS):
        return mask_phone(text)
    if any(tok in lower_key for tok in _SENSITIVE_DOB_KEYS):
        return mask_dob(text)
    if "email" in lower_key:
        return mask_email(text)
    if any(tok in lower_key for tok in _SENSITIVE_ID_KEYS):
        return mask_id(text)

    if isinstance(value, str):
        return mask_text(value)
    return value
