"""Root adapter exposing Aman's deterministic safety package as server.safety."""

from __future__ import annotations

from pathlib import Path

_AMAN_SAFETY_DIR = Path(__file__).resolve().parents[2] / "Aman" / "server" / "safety"
__path__ = [str(_AMAN_SAFETY_DIR)]

from .ambiguous import MockAmbiguousLLMProvider, classify_ambiguous, schedule_ambiguous_check
from .checker import DeterministicSafetyChecker, check
from .handoff import HandoffStore, build_handoff_packet, detect_human_request
from .masking import mask_dict, mask_scalar, mask_text, mask_turns
from .mock import mock_check
from .responses import RESPONSE_SCRIPTS, get_safety_response_text
from .types import AmbiguousResult, HandoffPacket, RedFlagResult

__all__ = [
    "AmbiguousResult",
    "DeterministicSafetyChecker",
    "HandoffPacket",
    "HandoffStore",
    "MockAmbiguousLLMProvider",
    "RESPONSE_SCRIPTS",
    "RedFlagResult",
    "build_handoff_packet",
    "check",
    "classify_ambiguous",
    "detect_human_request",
    "get_safety_response_text",
    "mask_dict",
    "mask_scalar",
    "mask_text",
    "mask_turns",
    "mock_check",
    "schedule_ambiguous_check",
]
