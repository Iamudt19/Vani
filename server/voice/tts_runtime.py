"""Bounded, lazy speech rendering for the deployed CarePlus HTTP application.

The HTTP deadline never releases the inference lock while ONNX is still running.
An overdue CPU job finishes in its single daemon worker; later requests fall back
to text instead of creating an unbounded queue. No patient text is logged or
written to disk. Audio cache entries are private to this process and expire.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import io
import logging
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time
from typing import Callable
import wave


LOG = logging.getLogger(__name__)


class SpeechUnavailable(Exception):
    """Safe, non-provider-specific response suitable for an HTTP client."""

    def __init__(self, message: str, *, code: str = "voice_unavailable", status: int = 503):
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class SpeechResult:
    audio: bytes
    queue_ms: float = 0
    synthesis_ms: float = 0
    cache_hit: bool = False

    @property
    def server_timing(self) -> str:
        return f'tts_queue;dur={self.queue_ms:.1f}, tts_synthesis;dur={self.synthesis_ms:.1f}'


@dataclass
class _Flight:
    key: str
    text: str
    voice: str
    speed: float
    created: float
    deadline: float
    cache: bool
    done: threading.Event = field(default_factory=threading.Event)
    started: threading.Event = field(default_factory=threading.Event)
    cancelled: bool = False
    result: SpeechResult | None = None
    error: SpeechUnavailable | None = None


class SpeechRuntime:
    """One serialized renderer, bounded admission, TTL cache and single flight.

    VANI_TTS_MODE=browser avoids importing either ONNX or hosted providers.
    Hosted synthesis additionally requires VANI_ALLOW_EXTERNAL_TTS=true: choosing
    a key elsewhere in the project must never silently enable paid calls or send
    patient text to a third party.
    """

    def __init__(self, root: Path, *, public: bool = False, mode: str | None = None,
                 deadline_seconds: float | None = None, queue_seconds: float | None = None,
                 max_pending: int | None = None, cache_seconds: float = 120,
                 cache_entries: int = 16, renderer: Callable | None = None):
        self.root = Path(root)
        self.public = public
        self.mode = (mode or os.getenv("VANI_TTS_MODE") or ("browser" if public else "kokoro")).strip().lower()
        if self.mode not in {"browser", "text", "kokoro", "cartesia", "elevenlabs"}:
            raise ValueError("VANI_TTS_MODE must be browser, text, kokoro, cartesia or elevenlabs.")
        self.deadline_seconds = max(.01, float(deadline_seconds if deadline_seconds is not None else os.getenv("VANI_TTS_DEADLINE_SECONDS", "15")))
        self.queue_seconds = max(.01, float(queue_seconds if queue_seconds is not None else os.getenv("VANI_TTS_QUEUE_SECONDS", "1.5")))
        self.max_pending = max(1, int(max_pending if max_pending is not None else os.getenv("VANI_TTS_MAX_PENDING", "2")))
        self.cache_seconds = max(0, cache_seconds)
        self.cache_entries = max(0, cache_entries)
        self._renderer = renderer
        self._synth = None
        self._state = threading.Lock()
        self._inference = threading.Lock()
        self._cache: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
        self._flights: dict[str, _Flight] = {}
        self._jobs: queue.Queue[_Flight] = queue.Queue(maxsize=self.max_pending)
        self._worker: threading.Thread | None = None

    @property
    def browser_speech_allowed(self) -> bool:
        return self.mode == "browser"

    def diagnostics(self) -> dict:
        """Cheap readiness detail; never loads a model or contacts a provider."""
        configured = True
        if self.mode == "kokoro":
            configured = (self.root / "voice.onnx").is_file() and (self.root / "voices.bin").is_file()
        elif self.mode in {"cartesia", "elevenlabs"}:
            configured = os.getenv("VANI_ALLOW_EXTERNAL_TTS", "").lower() == "true" and bool(os.getenv(self.mode.upper() + "_API_KEY"))
        return {"mode": self.mode, "configured": configured, "modelLoaded": self._synth is not None}

    def render(self, text: str, voice: str, speed: float, *, cache: bool = True) -> SpeechResult:
        if self.mode in {"browser", "text"}:
            raise SpeechUnavailable("Read the reply in chat or enable browser voice.", code="browser_tts" if self.mode == "browser" else "text_only", status=409)
        if not isinstance(text, str) or not text.strip() or len(text) > 600:
            raise SpeechUnavailable("Voice text must contain 1 to 600 characters.", code="invalid_voice", status=400)
        # Hash rather than retain another copy of patient text as a dictionary key.
        key = hashlib.sha256(f"{self.mode}\0{voice}\0{speed}\0{text}".encode()).hexdigest()
        now = time.monotonic()
        deadline = now + self.deadline_seconds
        with self._state:
            for old_key, (expires, _) in list(self._cache.items()):
                if expires <= now:
                    self._cache.pop(old_key, None)
            if cache and key in self._cache:
                _, audio = self._cache[key]
                self._cache.move_to_end(key)
                return SpeechResult(audio, cache_hit=True)
            flight = self._flights.get(key)
            if flight is None:
                if len(self._flights) >= self.max_pending:
                    raise SpeechUnavailable("Voice is busy. The reply is available in chat.", code="voice_busy")
                flight = _Flight(key, text, voice, speed, now, deadline, cache)
                self._flights[key] = flight
                self._jobs.put_nowait(flight)
                if self._worker is None:
                    self._worker = threading.Thread(target=self._run, name="vani-speech", daemon=True)
                    self._worker.start()
        queue_deadline = flight.created + self.queue_seconds
        # Queue and total deadlines apply to waiters too. Duplicate requests
        # share existing work, never another model invocation.
        while not flight.done.is_set():
            now = time.monotonic()
            if not flight.started.is_set() and now >= queue_deadline:
                with self._state:
                    if not flight.started.is_set():
                        flight.cancelled = True
                        raise SpeechUnavailable("Voice queue timed out. The reply is available in chat.", code="voice_queue_timeout")
            remaining = min(deadline, flight.deadline) - now
            if remaining <= 0:
                with self._state:
                    flight.cancelled = True
                raise SpeechUnavailable("Voice took too long. The reply is available in chat.", code="voice_timeout", status=504)
            flight.done.wait(min(.05, remaining))
        if flight.error:
            raise flight.error
        if time.monotonic() > min(deadline, flight.deadline):
            raise SpeechUnavailable("Voice took too long. The reply is available in chat.", code="voice_timeout", status=504)
        assert flight.result is not None
        return flight.result

    def _run(self):
        while True:
            flight = self._jobs.get()
            started = time.monotonic()
            try:
                with self._state:
                    if flight.cancelled or started - flight.created > self.queue_seconds:
                        raise SpeechUnavailable("Voice queue timed out. The reply is available in chat.", code="voice_queue_timeout")
                    flight.started.set()
                with self._inference:
                    render = self._renderer or self._render_audio
                    audio = render(flight.text, flight.voice, flight.speed, max(.01, flight.deadline - started))
                elapsed = time.monotonic()
                if not audio or len(audio) > 8 * 1024 * 1024:
                    raise SpeechUnavailable("Voice could not be generated. The reply is available in chat.")
                flight.result = SpeechResult(audio, (started-flight.created)*1000, (elapsed-started)*1000)
                with self._state:
                    if flight.cache and self.cache_entries and not flight.cancelled and elapsed <= flight.deadline and len(audio) <= 2 * 1024 * 1024:
                        self._cache[flight.key] = (elapsed + self.cache_seconds, audio)
                        while len(self._cache) > self.cache_entries or sum(len(item[1]) for item in self._cache.values()) > 16 * 1024 * 1024:
                            self._cache.popitem(last=False)
                LOG.info("Voice timings mode=%s queue_ms=%.1f synthesis_ms=%.1f", self.mode,
                         flight.result.queue_ms, flight.result.synthesis_ms)
            except SpeechUnavailable as exc:
                flight.error = exc
            except Exception:
                # Provider exceptions can contain text, keys or request URLs.
                flight.error = SpeechUnavailable("Voice unavailable. The reply is available in chat.")
            finally:
                # Release transcript references after work; cache stores only
                # expiring audio under a digest and no persistent recordings.
                flight.text = ""
                with self._state:
                    self._flights.pop(flight.key, None)
                    flight.done.set()
                self._jobs.task_done()

    def _render_audio(self, text, voice, speed, timeout):
        if self.mode in {"cartesia", "elevenlabs"} and voice != "kn_soumya":
            return self._hosted(text, voice, speed, timeout)
        if voice == "kn_soumya" and not self.public and Path("/usr/bin/say").is_file():
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "reply.wav"
                subprocess.run(["/usr/bin/say", "-v", "Soumya", "-r", str(round(165*speed)),
                                "-o", str(path), "--file-format=WAVE", "--data-format=LEI16@22050"],
                               input=text.encode(), check=True, timeout=timeout)
                return path.read_bytes()
        if voice == "kn_soumya":
            raise SpeechUnavailable("Use a Kannada-capable browser voice. The reply is available in chat.", code="kannada_voice_unavailable")
        if self._synth is None:
            model, voices = self.root / "voice.onnx", self.root / "voices.bin"
            if not model.is_file() or not voices.is_file():
                raise SpeechUnavailable("Local voice models are unavailable. The reply is available in chat.", code="voice_models_missing")
            from kokoro_onnx import Kokoro
            if self.public:
                import onnxruntime as ort
                options = ort.SessionOptions()
                options.intra_op_num_threads = options.inter_op_num_threads = 1
                options.add_session_config_entry("session.intra_op.allow_spinning", "0")
                session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
                self._synth = Kokoro.from_session(session, str(voices))
            else:
                self._synth = Kokoro(str(model), str(voices))
        style = .55*self._synth.get_voice_style("af_nicole") + .45*self._synth.get_voice_style("af_bella") if voice == "soft_warm" else voice
        samples, rate = self._synth.create(text, voice=style, speed=speed, lang="hi" if voice.startswith("h") else "en-us")
        return self._wav((samples.clip(-1, 1)*32767).astype("<i2").tobytes(), rate)

    @staticmethod
    def _wav(pcm, rate):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as out:
            out.setparams((1, 2, rate, 0, "NONE", ""))
            out.writeframes(pcm)
        return buf.getvalue()

    def _hosted(self, text, voice, speed, timeout):
        if os.getenv("VANI_ALLOW_EXTERNAL_TTS", "").lower() != "true":
            raise SpeechUnavailable("External voice has not been enabled by the hospital.", code="external_voice_disabled")
        key = os.getenv(self.mode.upper()+"_API_KEY", "").strip()
        if not key:
            raise SpeechUnavailable("Selected voice provider is not configured.", code="voice_not_configured")
        # Reuse existing WebSocket adapters; import only after explicit selection.
        from server.voice.providers.live_providers import CartesiaTTSProvider, ElevenLabsTTSProvider
        provider = CartesiaTTSProvider(key, voice_id=os.getenv("CARTESIA_VOICE_ID", "a0e99841-438c-4a64-b679-ae501e7d6091"), speed=speed) if self.mode == "cartesia" else ElevenLabsTTSProvider(key, voice_id=os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM"))

        async def collect():
            try:
                await provider.connect("http-voice")
                chunks = []
                size = 0
                async for chunk in provider.synthesize_stream(text, "hi" if voice.startswith("h") else "en", asyncio.Event()):
                    size += len(chunk)
                    if size > 8 * 1024 * 1024:
                        raise SpeechUnavailable("Voice response exceeded its limit.")
                    chunks.append(chunk)
                if not size:
                    raise SpeechUnavailable("Voice provider returned no audio.")
                return self._wav(b"".join(chunks), 16000)
            finally:
                await provider.close()

        async def bounded():
            return await asyncio.wait_for(collect(), timeout=timeout)
        return asyncio.run(bounded())
