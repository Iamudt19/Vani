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
    """Persistent multilingual streaming STT for English, Hindi and Kannada."""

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
            f"&model=nova-3&language=multi&language_hint=en&language_hint=hi&language_hint=kn&interim_results=true"
            f"&endpointing={self._endpoint_ms}&smart_format=true"
        )
        self._ws = await websockets.connect(
            url,
            additional_headers={"Authorization": f"Token {self._api_key}"},
        )
        self._recv_task = asyncio.create_task(self._reader_loop())

    async def _reader_loop(self) -> None:
        final_parts: list[str] = []
        last_lang = 'en'
        try:
            async for raw in self._ws:
                if self._closed:
                    break
                data = json.loads(raw)
                if data.get("type") != "Results":
                    continue
                channel = data.get("channel", {})
                alt = (channel.get("alternatives") or [{}])[0]
                transcript = (alt.get("transcript") or "").strip()
                is_final = bool(data.get("is_final"))
                speech_final = bool(data.get("speech_final"))
                detected_lang = next(iter(alt.get('languages') or []), None) or channel.get("detected_language") or last_lang
                last_lang = detected_lang
                if is_final and transcript:
                    final_parts.append(transcript)
                text = ' '.join(final_parts + ([transcript] if transcript and not is_final else []))
                if not text:
                    continue
                await self._queue.put(
                    STTEvent(
                        kind="final" if speech_final else "interim",
                        text=text,
                        lang=detected_lang,
                        is_endpoint=speech_final,
                        ts=time.time(),
                    )
                )
                if speech_final:
                    final_parts.clear()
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


def _scale_pcm16(pcm16: bytes, gain: float = 0.80) -> bytes:
    """Apply soft headroom gain to PCM16 mono bytes without numpy dependency."""
    if not pcm16 or gain >= 0.99:
        return pcm16
    import array

    arr = array.array("h")
    arr.frombytes(pcm16[: len(pcm16) - (len(pcm16) % 2)])
    for i in range(len(arr)):
        v = int(arr[i] * gain)
        arr[i] = 32767 if v > 32767 else (-32768 if v < -32768 else v)
    return arr.tobytes()


class CartesiaTTSProvider:
    """Persistent WebSocket streaming TTS via Cartesia Sonic-Latest (soft receptionist voice)."""

    name = "cartesia"

    def __init__(
        self,
        api_key: str,
        *,
        voice_id: str,
        sample_rate: int = 16000,
        speed: float = 0.90,
        soft_gain: float = 0.80,
    ) -> None:
        self._api_key = api_key
        self._voice_id = voice_id
        self._sample_rate = sample_rate
        self._speed = max(0.75, min(1.15, float(speed)))
        self._soft_gain = max(0.4, min(1.0, float(soft_gain)))
        self._ws: Any = None
        self._lock = asyncio.Lock()

    def set_voice_profile(self, *, voice: str | None = None, speed: float | None = None) -> None:
        if speed is not None:
            self._speed = max(0.75, min(1.15, float(speed)))
        if voice == "hf_alpha":
            self._voice_id = "85af14d6-1015-4897-a47f-23c723057239"
        elif voice == "am_michael":
            self._voice_id = "a825d201-a75b-4b03-8edb-3bf4471008cf"
        elif voice in {"soft_warm", "af_nicole", "af_bella", "af_sarah"}:
            self._voice_id = "6c6e47ac-862e-45ed-9c18-4b5882baa605"

    async def connect(self, session_id: str) -> None:
        _ = session_id
        url = (
            f"wss://api.cartesia.ai/tts/websocket"
            f"?api_key={self._api_key}&cartesia_version=2025-04-16"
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

        is_hindi = lang.startswith("hi")
        voice_id = (
            "85af14d6-1015-4897-a47f-23c723057239"
            if is_hindi
            else self._voice_id
        )

        async with self._lock:
            for attempt in range(2):
                if self._ws is None:
                    await self.connect("reconnect")
                context_id = f"ctx-{uuid.uuid4().hex[:12]}"
                payload = {
                    "context_id": context_id,
                    "model_id": "sonic-latest",
                    "transcript": text,
                    "language": "hi" if is_hindi else "en",
                    "voice": {"mode": "id", "id": voice_id},
                    "output_format": {
                        "container": "raw",
                        "encoding": "pcm_s16le",
                        "sample_rate": self._sample_rate,
                    },
                    "generation_config": {"speed": self._speed},
                }
                try:
                    await self._ws.send(json.dumps(payload))
                    while not cancel_event.is_set():
                        raw = await asyncio.wait_for(self._ws.recv(), timeout=8.0)
                        msg = json.loads(raw)
                        if msg.get("context_id") and msg.get("context_id") != context_id:
                            continue
                        if msg.get("error"):
                            break
                        if msg.get("data"):
                            yield _scale_pcm16(base64.b64decode(msg["data"]), self._soft_gain)
                        if msg.get("done") or msg.get("type") == "done":
                            break
                    if cancel_event.is_set() and self._ws is not None:
                        try:
                            await self._ws.send(json.dumps({"context_id": context_id, "cancel": True}))
                        except Exception:
                            pass
                    break
                except websockets.ConnectionClosed:
                    await self.close()
                    if attempt == 1:
                        break
                except Exception:
                    break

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
    """Instantiate configured TTS provider (Cartesia, ElevenLabs, local Kokoro, or zero-key mock)."""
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
    if config.tts_provider == "kokoro":
        from .kokoro_provider import KokoroTTSProvider, kokoro_models_available

        if kokoro_models_available():
            return KokoroTTSProvider(
                sample_rate=config.sample_rate,
                voice=config.kokoro_voice,
                speed=config.kokoro_speed,
                softness_peak=config.kokoro_softness,
            )
    return MockTTSProvider(sample_rate=config.sample_rate)
