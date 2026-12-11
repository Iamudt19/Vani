"""Contract types for /server/safety.

Uses shared /contracts types when available and falls back to local dataclasses
matching the agreed contract schema so /server/safety runs standalone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

try:
    from contracts import HandoffPacket, RedFlagResult  # type: ignore
except ImportError:

    @dataclass(frozen=True)
    class RedFlagResult:
        """Deterministic safety check result."""

        matched: bool
        category: str | None
        severity: Literal["emergency", "urgent"] | None
        response_key: str

    @dataclass(frozen=True)
    class HandoffPacket:
        """Escalation handoff packet sent to staff and dashboard."""

        handoff_id: str
        session_id: str
        reason: str
        urgency: Literal["emergency", "urgent", "normal"]
        summary: str
        collected_fields: dict[str, Any] = field(default_factory=dict)
        last_5_turns: list[dict[str, str]] = field(default_factory=list)
        created_at: str = ""


@dataclass(frozen=True)
class AmbiguousResult:
    """Output of the non-blocking ambiguous symptom classifier."""

    is_ambiguous: bool
    reason: str | None
    confidence: float
    urgency: Literal["urgent", "normal"] = "urgent"
    response_key: str = "urgent_triage_nurse"
    provider: str = "mock"
    latency_ms: float = 0.0
