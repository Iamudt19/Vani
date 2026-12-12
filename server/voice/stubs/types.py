"""Shared contract types and Protocols consumed (or exposed) by /server/voice.

These mirror the agreed /contracts specification so /server/voice can develop and
run independently before /contracts is merged at checkpoint C1.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, AsyncIterator, Literal, Protocol, runtime_checkable

Severity = Literal["emergency", "urgent"]
ChunkKind = Literal["speech", "filler", "tool_wait", "final"]
VoiceMode = Literal["optimized", "naive"]
TurnPath = Literal["llm", "fast_path", "safety"]
EventType = Literal[
    "transcript",
    "state_change",
    "tool_call",
    "escalation",
    "audit",
    "hold_update",
    "payment_event",
    "turn_metrics",
]


@dataclass(frozen=True, slots=True)
class RedFlagResult:
    """Output of safety.check(text, lang). Must execute in <20 ms."""

    matched: bool
    category: str | None = None
    severity: Severity | None = None
    response_key: str = ""


@dataclass(frozen=True, slots=True)
class AgentChunk:
    """Streaming unit yielded by agent.handle_turn."""

    kind: ChunkKind
    text: str


@dataclass(frozen=True, slots=True)
class HandoffPacket:
    """Packet returned by escalate_to_staff when handing off to hospital staff."""

    handoff_id: str
    session_id: str
    reason: str
    urgency: str
    summary: str
    collected_fields: dict[str, Any] = field(default_factory=dict)
    created_ts: float = 0.0


@dataclass(frozen=True, slots=True)
class TurnMetricsPayload:
    """Payload for turn_metrics dashboard events."""

    turn_id: str
    endpoint_ms: float
    stt_final_ms: float
    llm_ttft_ms: float
    tool_ms: float
    tts_ttfb_ms: float
    network_ms: float
    ms_to_first_audio: float
    mode: VoiceMode
    path: TurnPath
    time_to_useful_result_ms: float = 0.0
    interruption_stop_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    """Base envelope for every WebSocket event sent to the dashboard."""

    type: EventType
    session_id: str
    ts: float
    seq: int
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """Serialize envelope into flat JSON-ready event dict."""
        return {
            "type": self.type,
            "session_id": self.session_id,
            "ts": self.ts,
            "seq": self.seq,
            **self.payload,
        }


def dataclass_to_dict(obj: Any) -> dict[str, Any]:
    """Convert a dataclass instance to a plain dictionary."""
    return asdict(obj)


@runtime_checkable
class SafetyChecker(Protocol):
    """Protocol for deterministic safety gate (/server/safety)."""

    def check(self, text: str, lang: str) -> RedFlagResult:
        """Return immediate rule-based red-flag assessment (<20 ms)."""
        ...


@runtime_checkable
class AgentHandler(Protocol):
    """Protocol for conversational agent (/server/agent)."""

    def handle_turn(
        self, session_id: str, text: str, lang: str
    ) -> AsyncIterator[AgentChunk]:
        """Stream AgentChunk items for a single caller turn."""
        ...


@runtime_checkable
class StaffEscalator(Protocol):
    """Protocol for staff escalation (/server/tools or /server/safety)."""

    async def escalate_to_staff(
        self,
        session_id: str,
        reason: str,
        urgency: str,
        summary: str,
        collected_fields: dict[str, Any],
    ) -> HandoffPacket:
        """Create and dispatch a handoff packet to hospital staff."""
        ...


@runtime_checkable
class VoiceProactive(Protocol):
    """Protocol exposed by /server/voice for mid-call proactive speech."""

    async def say_proactive(self, session_id: str, text: str) -> None:
        """Speak text mid-call (e.g., from payment webhook)."""
        ...


@runtime_checkable
class EventBus(Protocol):
    """Protocol for emitting masked dashboard events over WebSocket."""

    async def emit(
        self, session_id: str, event_type: EventType, payload: dict[str, Any]
    ) -> EventEnvelope:
        """Emit an event with session_id, ts, seq and masked PII."""
        ...
