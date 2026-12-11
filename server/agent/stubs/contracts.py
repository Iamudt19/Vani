from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Literal, Protocol, runtime_checkable


SeverityLevel = Literal["emergency", "urgent"]
AgentChunkKind = Literal["speech", "filler", "tool_wait", "final"]
ResourceType = Literal["slot", "bed"]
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


@dataclass(frozen=True)
class RedFlagResult:
    """Output of deterministic safety check (<20 ms, pure rules)."""

    matched: bool
    category: str | None = None
    severity: SeverityLevel | None = None
    response_key: str = ""


@dataclass(frozen=True)
class KnowledgeResult:
    """Output of approved hospital knowledge base lookup."""

    answer: str
    source_id: str
    confidence: float


@dataclass(frozen=True)
class AgentChunk:
    """Streaming chunk yielded by agent.handle_turn."""

    kind: AgentChunkKind
    text: str


@dataclass(frozen=True)
class HandoffPacket:
    """Structured staff escalation packet produced by escalate_to_staff."""

    handoff_id: str
    session_id: str
    reason: str
    urgency: SeverityLevel | Literal["normal"]
    summary: str
    collected_fields: dict[str, Any] = field(default_factory=dict)
    last_5_turns: list[dict[str, str]] = field(default_factory=list)
    created_at: float = 0.0


@dataclass(frozen=True)
class EventEnvelope:
    """Base envelope for WebSocket dashboard events."""

    type: EventType
    session_id: str
    ts: float
    seq: int
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "session_id": self.session_id,
            "ts": self.ts,
            "seq": self.seq,
            **self.payload,
        }


@runtime_checkable
class SafetyService(Protocol):
    """Consumed by /server/agent from /server/safety (Aman)."""

    async def check(self, text: str, lang: str) -> RedFlagResult:
        ...


@runtime_checkable
class KnowledgeService(Protocol):
    """Consumed by /server/agent from /server/knowledge (Aman)."""

    async def search(self, query: str, lang: str) -> KnowledgeResult | None:
        ...


@runtime_checkable
class VoiceService(Protocol):
    """Consumed by /server/tools (payment webhook) from /server/voice (Udit)."""

    async def say_proactive(self, session_id: str, text: str) -> None:
        ...


@runtime_checkable
class EventBus(Protocol):
    """Consumed by /server/agent, /server/tools, /server/db to emit dashboard events."""

    async def emit(
        self,
        session_id: str,
        event_type: EventType,
        payload: dict[str, Any],
    ) -> EventEnvelope:
        ...


@runtime_checkable
class AgentService(Protocol):
    """Provided by /server/agent (Piyush) and consumed by /server/voice (Udit)."""

    def handle_turn(
        self, session_id: str, text: str, lang: str
    ) -> AsyncIterator[AgentChunk]:
        ...
