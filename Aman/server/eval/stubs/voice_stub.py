"""Consumer stub for Udit's voice.say_proactive interface.

Used by /server/eval to verify mid-call payment webhook announcements.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ProactiveUtterance:
    """Recorded proactive speech event emitted by the stub."""

    session_id: str
    text: str


class VoiceProactiveStub:
    """In-memory stub for voice.say_proactive(session_id, text)."""

    def __init__(self) -> None:
        self.utterances: list[ProactiveUtterance] = []

    async def say_proactive(self, session_id: str, text: str) -> None:
        """Record a proactive mid-call announcement for the given session."""
        self.utterances.append(ProactiveUtterance(session_id=session_id, text=text))

    def get_for_session(self, session_id: str) -> list[str]:
        """Return all proactive texts spoken for a session."""
        return [u.text for u in self.utterances if u.session_id == session_id]

    def clear(self) -> None:
        """Reset recorded utterances between eval runs."""
        self.utterances.clear()


_default_stub = VoiceProactiveStub()


async def say_proactive(session_id: str, text: str) -> None:
    """Module-level async function matching voice.say_proactive(session_id, text)."""
    await _default_stub.say_proactive(session_id, text)
