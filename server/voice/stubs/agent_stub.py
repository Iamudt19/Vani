"""Mock async agent.handle_turn stub consumed by /server/voice.

Simulates streaming AgentChunk responses across English and Hinglish journeys,
including optional tool_wait/filler chunks and clean cancellation support.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import AsyncIterator

from .types import AgentChunk


@dataclass(slots=True)
class StubAgentConfig:
    """Latency simulation knobs for local voice pipeline testing."""

    ttft_ms: float = 180.0
    inter_clause_ms: float = 70.0
    simulate_tool_wait: bool = False
    tool_wait_ms: float = 650.0


class StubAgentHandler:
    """Deterministic async mock implementing AgentHandler."""

    def __init__(self, config: StubAgentConfig | None = None) -> None:
        self._config = config or StubAgentConfig()

    async def handle_turn(
        self, session_id: str, text: str, lang: str = "en"
    ) -> AsyncIterator[AgentChunk]:
        """Yield streaming AgentChunk items for the given turn."""
        _ = session_id
        lowered = text.lower()
        is_hinglish = lang.startswith("hi") or any(
            token in lowered
            for token in ("kal", "aaj", "subah", "shaam", "karna", "hai", "haan", "namaste")
        )

        if self._config.simulate_tool_wait or any(
            k in lowered for k in ("book", "slot", "reschedule", "bed", "available")
        ):
            filler_text = (
                "Ji, main abhi available slots check kar rahi hoon."
                if is_hinglish
                else "Let me check the available slots for you."
            )
            await asyncio.sleep(min(self._config.ttft_ms, 120.0) / 1000.0)
            yield AgentChunk(kind="tool_wait", text=filler_text)
            await asyncio.sleep(self._config.tool_wait_ms / 1000.0)
        else:
            await asyncio.sleep(self._config.ttft_ms / 1000.0)

        clauses = _select_reply_clauses(lowered, is_hinglish)
        for idx, clause in enumerate(clauses):
            if idx > 0:
                await asyncio.sleep(self._config.inter_clause_ms / 1000.0)
            kind = "final" if idx == len(clauses) - 1 else "speech"
            yield AgentChunk(kind=kind, text=clause)


def _select_reply_clauses(lowered: str, is_hinglish: bool) -> list[str]:
    if "bed" in lowered:
        return (
            [
                "Ji bilkul, general ward aur ICU bed dono available hain.",
                "Aapka naam aur phone number confirm kar dijiye, main hold kar deti hoon.",
            ]
            if is_hinglish
            else [
                "Yes, we currently have a general ward bed available.",
                "Please share the patient's name and phone number so I can place a temporary hold.",
            ]
        )
    if "reschedule" in lowered or "kal" in lowered:
        return (
            [
                "Dr. Sharma ke paas kal subah 10 baje aur shaam 4 baje ka slot khali hai.",
                "Kaun sa time aapke liye behtar rahega?",
            ]
            if is_hinglish
            else [
                "Dr. Sharma has openings tomorrow at 10 AM and 4 PM.",
                "Which slot works better for you?",
            ]
        )
    if any(k in lowered for k in ("book", "appointment", "register")):
        return (
            [
                "Main aapki appointment book karne mein madad kar sakti hoon.",
                "Kripya apna poora naam aur mobile number batayein.",
            ]
            if is_hinglish
            else [
                "I can help you register and book an appointment right away.",
                "Could you please tell me your full name and phone number?",
            ]
        )
    return (
        [
            "Namaste, Vani hospital reception mein aapka swagat hai.",
            "Main aapki appointment ya bed booking mein kaise madad kar sakti hoon?",
        ]
        if is_hinglish
        else [
            "Hello, welcome to Vani hospital reception.",
            "How can I help you with an appointment or bed booking today?",
        ]
    )


_DEFAULT_AGENT = StubAgentHandler()


def handle_turn(
    session_id: str, text: str, lang: str = "en"
) -> AsyncIterator[AgentChunk]:
    """Module-level convenience matching `agent.handle_turn`."""
    return _DEFAULT_AGENT.handle_turn(session_id, text, lang)
