"""Provider interfaces for streaming STT and TTS."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import AsyncIterator, Literal, Protocol, runtime_checkable

STTKind = Literal["interim", "final"]


@dataclass(frozen=True, slots=True)
class STTEvent:
    """Streaming transcript unit emitted by an STTProvider."""

    kind: STTKind
    text: str
    lang: str = "en"
    is_endpoint: bool = False
    ts: float = 0.0


@runtime_checkable
class STTProvider(Protocol):
    """Persistent WebSocket streaming speech-to-text interface."""

    name: str

    async def connect(self, session_id: str) -> None:
        """Open a persistent STT connection for the session."""
        ...

    async def send_audio(self, pcm16: bytes) -> None:
        """Stream raw PCM16 audio bytes to STT."""
        ...

    def receive_events(self) -> AsyncIterator[STTEvent]:
        """Yield interim and final STTEvent objects."""
        ...

    async def inject_transcript(
        self, text: str, *, partial: bool = False, lang: str = "en"
    ) -> None:
        """Inject a transcript directly (used in mock/test/text mode)."""
        ...

    async def close(self) -> None:
        """Close the persistent STT connection."""
        ...


@runtime_checkable
class TTSProvider(Protocol):
    """Persistent WebSocket streaming text-to-speech interface."""

    name: str

    async def connect(self, session_id: str) -> None:
        """Open a persistent TTS connection for the session."""
        ...

    def synthesize_stream(
        self,
        text: str,
        lang: str,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[bytes]:
        """Stream raw PCM16 audio chunks, aborting promptly when cancel_event is set."""
        ...

    async def close(self) -> None:
        """Close the persistent TTS connection."""
        ...
