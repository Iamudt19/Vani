"""Live persistent-WebSocket STT and TTS providers (Deepgram, Cartesia, ElevenLabs)."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from typing import Any, AsyncIterator

import websockets

from ..config import VoiceConfig
from .base import STTEvent, STTProvider, TTSProvider
from .mock_providers import MockSTTProvider, MockTTSProvider


class DeepgramSTTProvider:
    """Persistent WebSocket streaming STT via Deepgram Nova (EN + HI/Hinglish multi)."""

    name = "deepgram"

    def __init__(self, api_key: str, *, sample_rate: int = 16000, endpoint_ms: float = 280.0) -> None:
        self._api_key = api_key
        self._sample_rate = sample_rate
        self._endpoint_ms = int(endpoint_ms)
        self._ws: Any = None
        self._queue: asyncio.Queue[STTEvent | None] = asyncio.Queue()
        self._recv_task: asyncio.Task[None] | None = None
        self._closed = False

    async def connect(self, session_id: str) -> None:
        _ = session_id
        url = (
            f"wss://api.deepgram.com/v1/listen"
            f"?encoding=linear16&sample_rate={self._sample_rate}&channels=1"
            f"&model=nova-2&language=multi&interim_results=true"
            f"&endpointing={self._endpoint_ms}&smart_format=true"
        )
        self._ws = await websockets.connect(
            url,
            additional_headers={"Authorization": f"Token {self._api_key}"},
        )
        self._recv_task = asyncio.create_task(self._reader_loop())

    async def _reader_loop(self) -> None:
        try:
            async for raw in self._ws:
                if self._closed:
                    break
                data = json.loads(raw)
                if data.get("type") != "Results":
                    continue
                alt = data.get("channel", {}).get("alternatives", [{}])[0]
                transcript = (alt.get("transcript") or "").strip()
                if not transcript:
                    continue
                is_final = bool(data.get("is_final"))
                speech_final = bool(data.get("speech_final"))
                detected_lang = data.get("channel", {}).get("detected_language") or "en"
                await self._queue.put(
                    STTEvent(
                        kind="final" if (is_final and speech_final) else "interim",
                        text=transcript,
                        lang=detected_lang,
                        is_endpoint=speech_final,
                        ts=time.time(),
                    )
                )
        except Exception:
            pass
        finally:
            await self._queue.put(None)

    async def send_audio(self, pcm16: bytes) -> None:
        if self._ws is not None and not self._closed:
            await self._ws.send(pcm16)

    async def inject_transcript(
        self, text: str, *, partial: bool = False, lang: str = "en"
    ) -> None:
        await self._queue.put(
            STTEvent(
                kind="interim" if partial else "final",
                text=text.strip(),
                lang=lang,
                is_endpoint=not partial,
                ts=time.time(),
            )
        )

    async def receive_events(self) -> AsyncIterator[STTEvent]:
        while not self._closed:
            item = await self._queue.get()
            if item is None:
                break
            yield item

    async def close(self) -> None:
        self._closed = True
        if self._ws is not None:
            try:
                await self._ws.send(json.dumps({"type": "CloseStream"}))
                await self._ws.close()
            except Exception:
                pass
        if self._recv_task is not None:
            self._recv_task.cancel()
        await self._queue.put(None)


class CartesiaTTSProvider:
    """Persistent WebSocket streaming TTS via Cartesia Sonic."""

    name = "cartesia"

    def __init__(
        self,
        api_key: str,
        *,
        voice_id: str,
        sample_rate: int = 16000,
    ) -> None:
        self._api_key = api_key
        self._voice_id = voice_id
        self._sample_rate = sample_rate
        self._ws: Any = None
        self._lock = asyncio.Lock()

    async def connect(self, session_id: str) -> None:
        _ = session_id
        url = (
            f"wss://api.cartesia.ai/tts/websocket"
            f"?api_key={self._api_key}&cartesia_version=2024-06-10"
        )
        self._ws = await websockets.connect(url)

    async def synthesize_stream(
        self,
        text: str,
        lang: str,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[bytes]:
        if cancel_event.is_set() or not text.strip():
            return
        if self._ws is None:
            await self.connect("reconnect")

        context_id = f"ctx-{uuid.uuid4().hex[:12]}"
        payload = {
            "context_id": context_id,
            "model_id": "sonic-2",
            "transcript": text,
            "language": "hi" if lang.startswith("hi") else "en",
            "voice": {"mode": "id", "id": self._voice_id},
            "output_format": {
                "container": "raw",
                "encoding": "pcm_s16le",
                "sample_rate": self._sample_rate,
            },
        }
        async with self._lock:
            await self._ws.send(json.dumps(payload))
            while not cancel_event.is_set():
                raw = await self._ws.recv()
                msg = json.loads(raw)
                if msg.get("context_id") != context_id:
                    continue
                if msg.get("data"):
                    yield base64.b64decode(msg["data"])
                if msg.get("done"):
                    break
            if cancel_event.is_set():
                try:
                    await self._ws.send(json.dumps({"context_id": context_id, "cancel": True}))
                except Exception:
                    pass

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None


class ElevenLabsTTSProvider:
    """Streaming WebSocket TTS via ElevenLabs Flash v2.5."""

    name = "elevenlabs"

    def __init__(self, api_key: str, *, voice_id: str, sample_rate: int = 16000) -> None:
        self._api_key = api_key
        self._voice_id = voice_id
        self._sample_rate = sample_rate
        self._ws: Any = None
        self._lock = asyncio.Lock()

    async def connect(self, session_id: str) -> None:
        _ = session_id
        fmt = f"pcm_{self._sample_rate}"
        url = (
            f"wss://api.elevenlabs.io/v1/text-to-speech/{self._voice_id}/stream-input"
            f"?model_id=eleven_flash_v2_5&output_format={fmt}"
        )
        self._ws = await websockets.connect(
            url, additional_headers={"xi-api-key": self._api_key}
        )
        await self._ws.send(
            json.dumps(
                {
                    "text": " ",
                    "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
                }
            )
        )

    async def synthesize_stream(
        self,
        text: str,
        lang: str,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[bytes]:
        _ = lang
        if cancel_event.is_set() or not text.strip():
            return
        async with self._lock:
            if self._ws is None:
                await self.connect("reconnect")
            await self._ws.send(json.dumps({"text": f"{text} ", "flush": True}))
            while not cancel_event.is_set():
                raw = await self._ws.recv()
                msg = json.loads(raw)
                if msg.get("audio"):
                    yield base64.b64decode(msg["audio"])
                if msg.get("isFinal"):
                    break
            if cancel_event.is_set():
                await self.close()

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None


def create_stt_provider(config: VoiceConfig) -> STTProvider:
    """Instantiate configured STT provider, falling back to zero-key mock."""
    if config.stt_provider == "deepgram" and config.deepgram_api_key and not config.use_mock_providers:
        return DeepgramSTTProvider(
            config.deepgram_api_key,
            sample_rate=config.sample_rate,
            endpoint_ms=config.endpoint_ms,
        )
    return MockSTTProvider(endpoint_ms=config.endpoint_ms)


def create_tts_provider(config: VoiceConfig) -> TTSProvider:
    """Instantiate configured TTS provider, falling back to zero-key mock."""
    if config.tts_provider == "cartesia" and config.cartesia_api_key and not config.use_mock_providers:
        return CartesiaTTSProvider(
            config.cartesia_api_key,
            voice_id=config.cartesia_voice_id,
            sample_rate=config.sample_rate,
        )
    if config.tts_provider == "elevenlabs" and config.elevenlabs_api_key and not config.use_mock_providers:
        return ElevenLabsTTSProvider(
            config.elevenlabs_api_key,
            voice_id=config.elevenlabs_voice_id,
            sample_rate=config.sample_rate,
        )
    return MockTTSProvider(sample_rate=config.sample_rate)
