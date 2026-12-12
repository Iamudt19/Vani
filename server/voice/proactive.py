"""Proactive mid-call speech registry exposing voice.say_proactive(session_id, text)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .pipeline import VoiceSession


class VoiceSessionRegistry:
    """Tracks active VoiceSession instances by session_id."""

    def __init__(self) -> None:
        self._sessions: dict[str, VoiceSession] = {}

    def register(self, session: VoiceSession) -> None:
        self._sessions[session.session_id] = session

    def unregister(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    def get(self, session_id: str) -> VoiceSession | None:
        return self._sessions.get(session_id)

    def list_session_ids(self) -> list[str]:
        return list(self._sessions.keys())


_REGISTRY = VoiceSessionRegistry()


def get_session_registry() -> VoiceSessionRegistry:
    """Return the global VoiceSessionRegistry singleton."""
    return _REGISTRY


async def say_proactive(session_id: str, text: str) -> bool:
    """Speak text mid-call on an active session (called by payment webhook).

    Returns True if the session was active and the message was spoken, False otherwise.
    """
    session = _REGISTRY.get(session_id)
    if session is None:
        return False
    await session.say_proactive(text)
    return True
