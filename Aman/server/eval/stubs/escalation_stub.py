"""Consumer stub for Piyush's escalate_to_staff interface.

Used by /server/eval to test Journey 3 safety escalation handoffs and PII masking.
"""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Literal
from uuid import uuid4

from .contracts_stub import HandoffPacket

_PHONE_RE = re.compile(r"\b(\+?\d[\d\s-]{6,}\d)\b")
_SENSITIVE_KEYS = {"phone", "mobile", "dob", "date_of_birth", "aadhaar", "gov_id", "id_number"}


def _mask_value(key: str, value: Any) -> Any:
    """Mask phone, DOB, and ID fields so stubs uphold the repo masking rule."""
    if value is None:
        return None
    text = str(value)
    if key.lower() in _SENSITIVE_KEYS:
        if len(text) <= 4:
            return "****"
        return f"{'*' * (len(text) - 4)}{text[-4:]}"
    return _PHONE_RE.sub(lambda m: f"***{m.group(1)[-4:]}", text)


async def escalate_to_staff(
    session_id: str,
    reason: str,
    urgency: Literal["emergency", "urgent", "normal"],
    summary: str,
    collected_fields: dict[str, Any],
) -> HandoffPacket:
    """Stub implementation of escalate_to_staff(...) returning a masked HandoffPacket."""
    masked_fields = {k: _mask_value(k, v) for k, v in collected_fields.items()}
    return HandoffPacket(
        handoff_id=f"hoff_{uuid4().hex[:8]}",
        session_id=session_id,
        reason=reason,
        urgency=urgency,
        summary=_mask_value("summary", summary),
        collected_fields=masked_fields,
        last_5_turns=[],
        created_at=datetime.now(timezone.utc).isoformat(),
    )
