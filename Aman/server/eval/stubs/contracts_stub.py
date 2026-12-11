"""Local stub mirror of shared /contracts types for Aman's /server/eval work.

Replace imports from this module with `contracts.*` once /contracts is merged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict


@dataclass(frozen=True)
class RedFlagResult:
    """Output of safety.check(text, lang)."""

    matched: bool
    category: str | None
    severity: Literal["emergency", "urgent"] | None
    response_key: str


@dataclass(frozen=True)
class KnowledgeResult:
    """Output of knowledge.search(query, lang)."""

    answer: str
    source_id: str
    confidence: float


@dataclass(frozen=True)
class AgentChunk:
    """Streamed chunk yielded by agent.handle_turn(session_id, text, lang)."""

    kind: Literal["speech", "filler", "tool_wait", "final"]
    text: str


@dataclass(frozen=True)
class HandoffPacket:
    """Output of escalate_to_staff(...)."""

    handoff_id: str
    session_id: str
    reason: str
    urgency: Literal["emergency", "urgent", "normal"]
    summary: str
    collected_fields: dict[str, Any] = field(default_factory=dict)
    last_5_turns: list[dict[str, str]] = field(default_factory=list)
    created_at: str = ""


class BaseEvent(TypedDict):
    """Common envelope fields required on every WebSocket event."""

    type: str
    session_id: str
    ts: str
    seq: int


class TurnMetricsPayload(TypedDict):
    """Payload for turn_metrics WebSocket events."""

    turn_id: str
    endpoint_ms: float
    stt_final_ms: float
    llm_ttft_ms: float
    tool_ms: float
    tts_ttfb_ms: float
    network_ms: float
    ms_to_first_audio: float
    mode: Literal["optimized", "naive"]
    path: Literal["llm", "fast_path", "safety"]
