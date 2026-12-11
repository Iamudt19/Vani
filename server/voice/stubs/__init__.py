"""Consumer stubs for /server/voice until /contracts is merged at C1."""

from .agent_stub import StubAgentConfig, StubAgentHandler, handle_turn
from .escalation_stub import StubStaffEscalator, escalate_to_staff, mask_fields, mask_pii_text
from .events_stub import StubEventBus
from .safety_stub import StubSafetyChecker, check
from .types import (
    AgentChunk,
    AgentHandler,
    ChunkKind,
    EventBus,
    EventEnvelope,
    EventType,
    HandoffPacket,
    RedFlagResult,
    SafetyChecker,
    Severity,
    StaffEscalator,
    TurnMetricsPayload,
    TurnPath,
    VoiceMode,
    VoiceProactive,
)

__all__ = [
    "AgentChunk",
    "AgentHandler",
    "ChunkKind",
    "EventBus",
    "EventEnvelope",
    "EventType",
    "HandoffPacket",
    "RedFlagResult",
    "SafetyChecker",
    "Severity",
    "StaffEscalator",
    "StubAgentConfig",
    "StubAgentHandler",
    "StubEventBus",
    "StubSafetyChecker",
    "StubStaffEscalator",
    "TurnMetricsPayload",
    "TurnPath",
    "VoiceMode",
    "VoiceProactive",
    "check",
    "escalate_to_staff",
    "handle_turn",
    "mask_fields",
    "mask_pii_text",
]
