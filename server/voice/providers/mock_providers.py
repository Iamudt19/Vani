"""Zero-key mock STT and TTS providers for local and CI execution."""

from __future__ import annotations

import asyncio
import math
import struct
import time
from typing import AsyncIterator

from .base import STTEvent


def synthesize_pcm16_tone(
    text: str,
    *,
    sample_rate: int = 16000,
    duration_ms: int | None = None,
    freq_hz: float = 440.0,
    amplitude: int = 3200,
) -> bytes:
    """Generate clean, soft PCM16 mono audio bytes proportional to text length."""
    if duration_ms is None:
        duration_ms = max(240, min(1800, len(text) * 28))
    num_samples = int(sample_rate * duration_ms / 1000)
    fade_samples = min(160, num_samples // 4)
    samples = bytearray()
    for i in range(num_samples):
        env = 1.0
        if fade_samples > 0:
            if i < fade_samples:
                env = i / fade_samples
            elif i > num_samples - fade_samples:
                env = (num_samples - i) / fade_samples
        # Gentle two-harmonic chime so browser audio playback is pleasant and audible
        val = (
            math.sin(2.0 * math.pi * freq_hz * i / sample_rate) * 0.7
            + math.sin(2.0 * math.pi * (freq_hz * 1.5) * i / sample_rate) * 0.3
        )
        sample_int = max(-32767, min(32767, int(amplitude * env * val)))
        samples.extend(struct.pack("<h", sample_int))
    return bytes(samples)


class MockSTTProvider:
    """Persistent queue-backed mock STT supporting interim partials, endpointing, and audio energy VAD."""

    name = "mock-stt"

    def __init__(
        self,
        *,
        endpoint_ms: float = 280.0,
        chunk_delay_ms: float = 40.0,
    ) -> None:
        self._endpoint_ms = endpoint_ms
        self._chunk_delay_ms = chunk_delay_ms
        self._queue: asyncio.Queue[STTEvent | None] = asyncio.Queue()
        self._connected = False
        self._audio_bytes_in_turn = 0

    async def connect(self, session_id: str) -> None:
        _ = session_id
        self._connected = True

    async def send_audio(self, pcm16: bytes) -> None:
        """Track audio bytes; real transcription can also be driven via inject_transcript."""
        if self._connected:
            self._audio_bytes_in_turn += len(pcm16)

    async def inject_transcript(
        self, text: str, *, partial: bool = False, lang: str = "en"
    ) -> None:
        """Emit partial or final STT events (simulating streaming recognition)."""
        cleaned = text.strip()
        if not cleaned:
            return
        if partial:
            await self._queue.put(
                STTEvent(kind="interim", text=cleaned, lang=lang, is_endpoint=False, ts=time.time())
            )
            return

        words = cleaned.split()
        if len(words) >= 4:
            mid = max(2, len(words) // 2)
            await self._queue.put(
                STTEvent(
                    kind="interim",
                    text=" ".join(words[:mid]),
                    lang=lang,
                    is_endpoint=False,
                    ts=time.time(),
                )
            )
            if self._chunk_delay_ms > 0:
                await asyncio.sleep(self._chunk_delay_ms / 1000.0)
            await self._queue.put(
                STTEvent(
                    kind="interim",
                    text=cleaned,
                    lang=lang,
                    is_endpoint=False,
                    ts=time.time(),
                )
            )
            if self._chunk_delay_ms > 0:
                await asyncio.sleep(self._chunk_delay_ms / 1000.0)

        await self._queue.put(
            STTEvent(
                kind="final",
                text=cleaned,
                lang=lang,
                is_endpoint=True,
                ts=time.time(),
            )
        )
        self._audio_bytes_in_turn = 0

    async def receive_events(self) -> AsyncIterator[STTEvent]:
        while self._connected:
            item = await self._queue.get()
            if item is None:
                break
            yield item

    async def close(self) -> None:
        self._connected = False
        await self._queue.put(None)


class MockTTSProvider:
    """Zero-key streaming PCM16 mock TTS with configurable TTFB and instant cancellation."""

    name = "mock-tts"

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        ttfb_ms: float = 95.0,
        frame_ms: int = 20,
    ) -> None:
        self._sample_rate = sample_rate
        self._ttfb_ms = ttfb_ms
        self._frame_ms = frame_ms
        self._connected = False

    async def connect(self, session_id: str) -> None:
        _ = session_id
        self._connected = True

    async def synthesize_stream(
        self,
        text: str,
        lang: str,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[bytes]:
        if cancel_event.is_set() or not text.strip():
            return

        if self._ttfb_ms > 0:
            try:
                await asyncio.wait_for(cancel_event.wait(), timeout=self._ttfb_ms / 1000.0)
                return  # Cancelled before first byte
            except asyncio.TimeoutError:
                pass

        freq = 493.88 if lang.startswith("hi") else 440.0
        pcm = synthesize_pcm16_tone(text, sample_rate=self._sample_rate, freq_hz=freq)
        bytes_per_frame = int(self._sample_rate * (self._frame_ms / 1000.0)) * 2
        for offset in range(0, len(pcm), bytes_per_frame):
            if cancel_event.is_set():
                return
            yield pcm[offset : offset + bytes_per_frame]
            await asyncio.sleep(0)

    async def close(self) -> None:
        self._connected = False
