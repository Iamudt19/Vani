"""Shared service contracts and DTOs across voice, agent, safety, knowledge, and tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Literal, Protocol, runtime_checkable

from .events import EventEnvelope, EventType

SeverityLevel = Literal["emergency", "urgent"]
AgentChunkKind = Literal["speech", "filler", "tool_wait", "final"]
ResourceType = Literal["appointment", "bed"]


@dataclass(frozen=True, slots=True)
class RedFlagResult:
    """Output of deterministic safety check (<20 ms, pure rules)."""

    matched: bool
    category: str | None = None
    severity: SeverityLevel | None = None
    response_key: str = ""


@dataclass(frozen=True, slots=True)
class KnowledgeResult:
    """Output of approved hospital knowledge base lookup."""

    answer: str
    source_id: str
    confidence: float


@dataclass(frozen=True, slots=True)
class AgentChunk:
    """Streaming unit yielded by agent.handle_turn."""

    kind: AgentChunkKind
    text: str


@dataclass(frozen=True, slots=True)
class HandoffPacket:
    """Structured staff escalation packet produced by escalate_to_staff."""

    handoff_id: str
    session_id: str
    reason: str
    urgency: SeverityLevel | Literal["normal"]
    summary: str
    collected_fields: dict[str, Any] = field(default_factory=dict)
    last_5_turns: list[dict[str, str]] = field(default_factory=list)
    created_at: str = ""
    status: Literal["ringing", "staff_accepted", "no_answer", "queued", "connected", "unanswered", "resolved"] = "ringing"
    queue: str = "urgent_triage_escalation"
    assigned_owner: str = "triage_charge_nurse"
    staff_id: str | None = None
    caller_notified_text: str = ""


@runtime_checkable
class SafetyService(Protocol):
    async def check(self, text: str, lang: str) -> RedFlagResult:
        ...


@runtime_checkable
class KnowledgeService(Protocol):
    async def search(self, query: str, lang: str) -> KnowledgeResult | None:
        ...


@runtime_checkable
class VoiceService(Protocol):
    async def say_proactive(self, session_id: str, text: str) -> bool:
        ...


@runtime_checkable
class EventBus(Protocol):
    async def emit(
        self, session_id: str, event_type: EventType, payload: dict[str, Any]
    ) -> EventEnvelope:
        ...


@runtime_checkable
class AgentService(Protocol):
    def handle_turn(
        self, session_id: str, text: str, lang: str
    ) -> AsyncIterator[AgentChunk]:
        ...
