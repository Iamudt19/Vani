"""Shared event models and normalization for /contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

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
class TurnMetricsPayload:
    """Per-turn voice latency & interruption metrics."""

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
    time_to_useful_result_ms: float = 0.0
    interruption_stop_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    """Base WebSocket envelope emitted to staff dashboard and audit log."""

    type: EventType
    session_id: str
    ts: str
    seq: int
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "session_id": self.session_id,
            "ts": self.ts,
            "seq": self.seq,
            "payload": self.payload,
            **self.payload,
        }
