from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ProactiveUtterance:
    session_id: str
    text: str


@dataclass
class MockVoiceService:
    """In-process stub for Udit's voice.say_proactive used by payment webhooks."""

    spoken: list[ProactiveUtterance] = field(default_factory=list)

    async def say_proactive(self, session_id: str, text: str) -> None:
        self.spoken.append(ProactiveUtterance(session_id=session_id, text=text))

    def for_session(self, session_id: str) -> list[str]:
        return [item.text for item in self.spoken if item.session_id == session_id]
