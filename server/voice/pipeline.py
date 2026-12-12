"""Pipecat-based voice pipeline with safety-first gating, speculative start,
clause-level TTS, pre-synthesized fillers/safety audio, barge-in, and naive mode.
"""

from __future__ import annotations

import asyncio
import difflib
import inspect
import time
import uuid
from collections import deque
from typing import Any, Awaitable, Callable

from pipecat.frames.frames import (
    EndFrame,
    Frame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    TTSAudioRawFrame,
    TextFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineTask
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from server.safety import mask_text

from .audio_cache import AudioCache
from .clause_buffer import ClauseSplitter
from .config import VoiceConfig, VoiceMode
from .metrics import TurnMetricsCollector, TurnTimingState
from .providers.base import STTEvent, STTProvider, TTSProvider
from .stubs.types import AgentHandler, EventBus, SafetyChecker, StaffEscalator

AudioSink = Callable[[bytes, str | None, bool], Awaitable[None]]
ControlSink = Callable[[dict[str, Any]], Awaitable[None]]


def text_similarity(a: str, b: str) -> float:
    """Normalized similarity score [0.0, 1.0] for speculative vs final transcript."""
    na = " ".join(a.lower().strip().split())
    nb = " ".join(b.lower().strip().split())
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


class InboundAudioProcessor(FrameProcessor):
    """Receives caller audio + VAD events, forwards PCM to STT, triggers barge-in."""

    def __init__(self, session: VoiceSession) -> None:
        super().__init__()
        self._session = session

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            await self._session.stt.send_audio(frame.audio)
            return
        if isinstance(frame, UserStartedSpeakingFrame):
            await self._session.trigger_barge_in(reason="caller_speech")
            await self.push_frame(InterruptionFrame(), direction)
            return
        if isinstance(frame, UserStoppedSpeakingFrame):
            self._session._record_vad_end_timestamps(reset_client_ms=False)
            await self._session._flush_stt_on_vad_end()
            return
        await self.push_frame(frame, direction)


class SafetyAndDialogProcessor(FrameProcessor):
    """Runs safety.check FIRST, then speculative/clause-level or naive agent+TTS."""

    def __init__(self, session: VoiceSession) -> None:
        super().__init__()
        self._session = session

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InterimTranscriptionFrame):
            await self._session.on_interim_transcript(frame.text, getattr(frame, "language", "en") or "en")
            return
        if isinstance(frame, TranscriptionFrame):
            await self._session.on_final_transcript(frame.text, getattr(frame, "language", "en") or "en")
            return
        await self.push_frame(frame, direction)


class OutboundTransportProcessor(FrameProcessor):
    """Routes TTSAudioRawFrame, control/flush frames, and transcripts to the client."""

    def __init__(self, session: VoiceSession) -> None:
        super().__init__()
        self._session = session

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InterruptionFrame):
            await self._session.emit_flush_control()
            return
        if isinstance(frame, TTSAudioRawFrame):
            await self._session.deliver_audio_chunk(frame.audio)
            return
        if isinstance(frame, TextFrame):
            await self._session.send_control({"type": "assistant_text", "text": frame.text})
            return
        await self.push_frame(frame, direction)


class VoiceSession:
    """Manages one live caller session backed by a Pipecat Pipeline."""

    def __init__(
        self,
        *,
        session_id: str,
        config: VoiceConfig,
        stt: STTProvider,
        tts: TTSProvider,
        safety: SafetyChecker,
        agent: AgentHandler,
        escalator: StaffEscalator,
        event_bus: EventBus,
        metrics: TurnMetricsCollector,
        audio_cache: AudioCache,
        on_audio: AudioSink,
        on_control: ControlSink,
    ) -> None:
        self.session_id = session_id
        self.config = config
        self.mode: VoiceMode = config.mode
        self.stt = stt
        self.tts = tts
        self.safety = safety
        self.agent = agent
        self.escalator = escalator
        self.event_bus = event_bus
        self.metrics = metrics
        self.audio_cache = audio_cache
        self._on_audio = on_audio
        self._on_control = on_control

        self._state = "listening"
        self._last_5_turns: deque[dict[str, str]] = deque(maxlen=5)
        self._collected_fields: dict[str, Any] = {}

        self._tts_cancel = asyncio.Event()
        self._turn_task: asyncio.Task[None] | None = None
        self._speculative_task: asyncio.Task[None] | None = None
        self._speculative_text = ""
        self._speculative_confirmed = asyncio.Event()
        self._last_partial_text = ""
        self._safety_triggered_turn = False

        self._current_timing: TurnTimingState | None = None
        self._timing_by_turn: dict[str, TurnTimingState] = {}
        self._turn_counter = 0
        self._response_seq = 0
        self._active_response_id: str | None = None
        self._active_turn_gen = 0
        self._caller_speaking = False
        self._proactive_queue: deque[str] = deque()
        self._announced_proactive: set[str] = set()
        self._spoken_clauses: list[str] = []
        self._last_t0_client_ms: float | None = None
        self._last_t0_mono_ms: float | None = None
        self._bot_speaking = False

        self._stt_reader_task: asyncio.Task[None] | None = None
        self._runner_task: asyncio.Task[None] | None = None
        self._inbound = InboundAudioProcessor(self)
        self._dialog = SafetyAndDialogProcessor(self)
        self._outbound = OutboundTransportProcessor(self)
        self._pipeline = Pipeline([self._inbound, self._dialog, self._outbound])
        self._task = PipelineTask(
            self._pipeline,
            cancel_on_idle_timeout=False,
            check_dangling_tasks=False,
            enable_turn_tracking=False,
        )
        self._runner = PipelineRunner(
            handle_sigint=False,
            handle_sigterm=False,
            check_dangling_tasks=False,
        )

    async def start(self) -> None:
        """Connect persistent STT/TTS WebSockets and start Pipecat PipelineRunner."""
        await self.stt.connect(self.session_id)
        await self.tts.connect(self.session_id)
        self._runner_task = asyncio.create_task(self._runner.run(self._task))
        self._stt_reader_task = asyncio.create_task(self._pump_stt_events())
        await self._set_state("listening", "session_started")

    async def send_ai_disclosure(self, lang: str = "en") -> None:
        """Speak initial warm Frontdesk AI greeting when a caller joins."""
        from datetime import datetime, timedelta, timezone

        ist_hour = datetime.now(timezone(timedelta(hours=5, minutes=30))).hour
        part = "Good morning" if ist_hour < 12 else ("Good afternoon" if ist_hour < 17 else "Good evening")
        msg = (
            "Namaste, CarePlus Hospital mein aapka swagat hai. Main Vani hoon, aapki AI receptionist. Aaj main aapki kya madad kar sakti hoon?"
            if lang.startswith("hi")
            else f"{part}, CarePlus Hospital. I'm Vani, your AI receptionist. How may I help you today?"
        )
        await self.say_proactive(msg)

    async def close(self) -> None:
        """Cancel active turns and close Pipecat task + persistent provider sockets."""
        await self._cancel_active_generation()
        if self._stt_reader_task is not None:
            self._stt_reader_task.cancel()
        try:
            await self._task.queue_frame(EndFrame())
        except Exception:
            pass
        if self._runner_task is not None:
            try:
                await asyncio.wait_for(self._runner_task, timeout=2.0)
            except Exception:
                self._runner_task.cancel()
        await self.stt.close()
        await self.tts.close()

    async def set_mode(self, mode: VoiceMode) -> None:
        self.mode = mode
        await self._on_control({"type": "mode_changed", "mode": mode})

    async def set_voice_profile(self, *, voice: str | None = None, speed: float | None = None) -> None:
        setter = getattr(self.tts, "set_voice_profile", None)
        if callable(setter):
            setter(voice=voice, speed=speed)
            await self._on_control({"type": "voice_profile_changed", "voice": voice, "speed": speed})

    async def push_audio(self, pcm16: bytes) -> None:
        await self._task.queue_frame(
            InputAudioRawFrame(audio=pcm16, sample_rate=self.config.sample_rate, num_channels=1)
        )

    async def inject_text_turn(self, text: str, *, lang: str = "en", t0_client_ms: float | None = None) -> None:
        if self._bot_speaking or self._turn_task is not None or self._speculative_task is not None:
            await self.trigger_barge_in(reason="text_turn")
        self._caller_speaking = False
        self._record_vad_end_timestamps(t0_client_ms=t0_client_ms, reset_client_ms=True)
        await self.stt.inject_transcript(text, partial=False, lang=lang)

    def _next_response_id(self) -> str:
        self._response_seq += 1
        rid = f"resp-{self._response_seq}"
        self._active_response_id = rid
        return rid

    def mark_caller_speaking(self, speaking: bool) -> None:
        self._caller_speaking = speaking

    def _record_vad_end_timestamps(
        self,
        *,
        t0_client_ms: float | None = None,
        reset_client_ms: bool = True,
    ) -> None:
        self._caller_speaking = False
        self._last_t0_mono_ms = time.perf_counter() * 1000.0
        if reset_client_ms:
            self._last_t0_client_ms = t0_client_ms
        if self._current_timing is not None and not self._current_timing.first_audio_sent:
            self._current_timing.t_endpoint_ms = self._last_t0_mono_ms

    async def _flush_stt_on_vad_end(self) -> None:
        flush_fn = getattr(self.stt, "flush_audio_on_vad_end", None)
        if callable(flush_fn):
            await flush_fn()

    def mark_vad_speech_end(self, *, t0_client_ms: float | None = None) -> None:
        self._record_vad_end_timestamps(t0_client_ms=t0_client_ms)
        flush_fn = getattr(self.stt, "flush_audio_on_vad_end", None)
        if callable(flush_fn):
            # Queue behind any pending InputAudioRawFrame items in Pipecat's FIFO.
            asyncio.create_task(self._task.queue_frame(UserStoppedSpeakingFrame()))
        if self._proactive_queue and self._turn_task is None:
            asyncio.create_task(self.flush_proactive_queue())

    async def record_client_audio_played(self, turn_id: str, t_audio_client_ms: float) -> None:
        timing = self._timing_by_turn.get(turn_id)
        if timing is None:
            return
        timing.t_client_first_audio_ms = t_audio_client_ms
        await self.metrics.finalize_and_emit(self.session_id, timing)

    async def trigger_barge_in(self, *, reason: str = "caller_speech") -> float:
        """Immediately stop TTS/agent generation, drop stale response_id, and flush client audio."""
        t0 = time.perf_counter()
        if reason in {"caller_speech", "client_vad_start", "caller_interrupt"}:
            self._caller_speaking = True
        self._active_turn_gen += 1
        cancelled_rid = self._active_response_id
        self._active_response_id = None
        was_speaking = self._bot_speaking or self._turn_task is not None or self._speculative_task is not None
        await self._cancel_active_generation()
        await self.emit_flush_control(cancelled_response_id=cancelled_rid)
        if self._spoken_clauses:
            partial_spoken = " ".join(self._spoken_clauses).strip()
            self._last_5_turns.append({"role": "agent", "text": mask_text(f"{partial_spoken} [interrupted]")})
            self._spoken_clauses.clear()
        stop_ms = (time.perf_counter() - t0) * 1000.0
        if self._current_timing is not None:
            self._current_timing.interruption_stop_ms = round(stop_ms, 2)
        self.metrics.record_interruption_stop(stop_ms)
        if was_speaking:
            await self._set_state("listening", f"barge_in:{reason}")
        return stop_ms

    async def handle_talk_to_person(self) -> None:
        """Explicit caller request to speak with human staff."""
        await self.trigger_barge_in(reason="talk_to_person")
        self._caller_speaking = False
        summary = "Caller requested direct transfer to hospital staff."
        packet = await self._call_escalate(
            reason="caller_requested_human",
            urgency="urgent",
            summary=summary,
            collected_fields=self._collected_fields,
        )
        await self.event_bus.emit(
            self.session_id,
            "escalation",
            {
                "handoff_id": getattr(packet, "handoff_id", ""),
                "reason": packet.reason,
                "urgency": packet.urgency,
                "status": getattr(packet, "status", "no_answer"),
                "queue": getattr(packet, "queue", "urgent_triage_escalation"),
                "assigned_owner": getattr(packet, "assigned_owner", "triage_charge_nurse"),
                "summary": packet.summary,
                "collected_fields": packet.collected_fields,
                "last_5_turns": list(self._last_5_turns),
            },
        )
        msg = getattr(packet, "caller_notified_text", "") or (
            "Connecting you to our reception desk right now. Please stay on the line."
            if getattr(packet, "status", "") in {"connected", "staff_accepted"}
            else "No staff member picked up right now. Your urgent case is escalated to the on-duty triage charge nurse; if this is a medical emergency please call 108 immediately."
        )
        await self.say_proactive(msg)

    async def flush_proactive_queue(self) -> None:
        while self._proactive_queue and not self._caller_speaking and self._turn_task is None:
            msg = self._proactive_queue.popleft()
            await self.say_proactive(msg)

    async def say_proactive(self, text: str) -> None:
        """Speak text mid-call at the next quiet opportunity without talking over the caller."""
        cleaned = text.strip()
        if not cleaned or cleaned in self._announced_proactive:
            return
        if self._caller_speaking or (self._turn_task is not None and not self._turn_task.done()):
            if cleaned not in self._proactive_queue:
                self._proactive_queue.append(cleaned)
            return

        self._announced_proactive.add(cleaned)
        self._tts_cancel.clear()
        rid = self._next_response_id()
        self._bot_speaking = True
        await self._set_state("speaking", "proactive")
        await self.event_bus.emit(
            self.session_id,
            "transcript",
            {"role": "agent", "text": cleaned, "partial": False},
        )
        await self._on_control({"type": "assistant_text", "text": cleaned, "proactive": True, "response_id": rid})
        first = True
        async for chunk in self.tts.synthesize_stream(cleaned, "en", self._tts_cancel):
            if self._tts_cancel.is_set() or rid != self._active_response_id:
                break
            if first:
                await self._on_control({"type": "response_start", "response_id": rid, "turn_id": None})
                first = False
            await self._on_audio(chunk, None, False)
        self._bot_speaking = False
        await self._set_state("listening", "proactive_done")

    async def emit_flush_control(self, *, cancelled_response_id: str | None = None) -> None:
        self._bot_speaking = False
        await self._on_control(
            {
                "type": "flush_audio",
                "cancelled_response_id": cancelled_response_id,
                "ts": time.time(),
            }
        )

    async def send_control(self, payload: dict[str, Any]) -> None:
        await self._on_control(payload)

    async def deliver_audio_chunk(self, pcm16: bytes, *, response_id: str | None = None) -> None:
        if self._tts_cancel.is_set():
            return
        if response_id is not None and response_id != self._active_response_id:
            return
        timing = self._current_timing
        turn_id = timing.turn_id if timing is not None else None
        is_first = False
        if timing is not None and not timing.first_audio_sent:
            timing.first_audio_sent = True
            timing.t_server_send_first_audio_ms = time.perf_counter() * 1000.0
            is_first = True
        self._bot_speaking = True
        await self._on_audio(pcm16, turn_id, is_first)

    async def _pump_stt_events(self) -> None:
        try:
            async for ev in self.stt.receive_events():
                await self._handle_stt_event(ev)
        except asyncio.CancelledError:
            pass

    async def _handle_stt_event(self, ev: STTEvent) -> None:
        if ev.kind == "interim":
            await self._task.queue_frame(
                InterimTranscriptionFrame(text=ev.text, user_id=self.session_id, timestamp=str(ev.ts))
            )
        else:
            await self._task.queue_frame(
                TranscriptionFrame(text=ev.text, user_id=self.session_id, timestamp=str(ev.ts))
            )

    async def _run_safety_check(self, text: str, lang: str) -> Any:
        res = self.safety.check(text, lang)
        if inspect.isawaitable(res):
            return await res
        return res

    async def _call_escalate(
        self,
        *,
        reason: str,
        urgency: str,
        summary: str,
        collected_fields: dict[str, Any],
    ) -> Any:
        sig = inspect.signature(self.escalator.escalate_to_staff)
        kwargs: dict[str, Any] = {
            "session_id": self.session_id,
            "reason": reason,
            "urgency": urgency,
            "summary": summary,
            "collected_fields": collected_fields,
        }
        if "last_5_turns" in sig.parameters:
            kwargs["last_5_turns"] = list(self._last_5_turns)
        return await self.escalator.escalate_to_staff(**kwargs)

    async def on_interim_transcript(self, text: str, lang: str) -> None:
        await self.event_bus.emit(
            self.session_id,
            "transcript",
            {"role": "caller", "text": text, "partial": True},
        )
        await self._on_control({"type": "transcript", "role": "user", "text": text, "partial": True})

        red_flag = await self._run_safety_check(text, lang)
        if red_flag.matched:
            if not self._safety_triggered_turn:
                self._safety_triggered_turn = True
                await self._handle_safety_match(
                    text,
                    lang,
                    red_flag.category or "emergency",
                    red_flag.severity or "emergency",
                    red_flag.response_key,
                )
            return

        if self.mode == "naive" or self._safety_triggered_turn:
            return

        words = text.strip().split()
        normalized = text.strip()
        is_stable = (normalized == self._last_partial_text and len(words) >= self.config.speculative_min_words) or (
            len(words) >= self.config.speculative_min_words + 3
        )
        self._last_partial_text = normalized
        if is_stable and self._speculative_task is None:
            timing = self._new_timing("optimized")
            self._current_timing = timing
            self._speculative_text = normalized
            self._speculative_confirmed.clear()
            self._speculative_task = asyncio.create_task(
                self._run_optimized_turn(normalized, lang, timing, speculative=True)
            )

    async def on_final_transcript(self, text: str, lang: str) -> None:
        now_ms = time.perf_counter() * 1000.0
        await self.event_bus.emit(
            self.session_id,
            "transcript",
            {"role": "caller", "text": text, "partial": False},
        )
        await self._on_control({"type": "transcript", "role": "user", "text": text, "partial": False})
        self._last_5_turns.append({"role": "caller", "text": mask_text(text)})

        red_flag = await self._run_safety_check(text, lang)
        if red_flag.matched:
            if not self._safety_triggered_turn:
                self._safety_triggered_turn = True
                await self._handle_safety_match(
                    text,
                    lang,
                    red_flag.category or "emergency",
                    red_flag.severity or "emergency",
                    red_flag.response_key,
                )
            self._safety_triggered_turn = False
            self._last_partial_text = ""
            return

        if self._safety_triggered_turn:
            self._safety_triggered_turn = False
            self._last_partial_text = ""
            return

        self._last_partial_text = ""

        if self.mode == "naive":
            await self._cancel_active_generation()
            timing = self._new_timing("naive")
            timing.t_endpoint_ms = self._last_t0_mono_ms or timing.t0_mono_ms
            timing.t_stt_final_ms = now_ms
            self._current_timing = timing
            self._turn_task = asyncio.create_task(self._run_naive_turn(text, lang, timing))
            return

        if self._speculative_task is not None and not self._speculative_task.done():
            sim = text_similarity(self._speculative_text, text)
            if sim >= self.config.speculative_diff_threshold:
                if self._current_timing is not None:
                    self._current_timing.t_stt_final_ms = now_ms
                    if self._current_timing.t_endpoint_ms is None:
                        self._current_timing.t_endpoint_ms = self._last_t0_mono_ms or self._current_timing.t0_mono_ms
                self._speculative_confirmed.set()
                self._turn_task = self._speculative_task
                self._speculative_task = None
                return
            self._speculative_task.cancel()
            try:
                await self._speculative_task
            except asyncio.CancelledError:
                pass
            self._speculative_task = None

        timing = self._new_timing("optimized")
        timing.t_endpoint_ms = self._last_t0_mono_ms or timing.t0_mono_ms
        timing.t_stt_final_ms = now_ms
        self._current_timing = timing
        self._speculative_confirmed.set()
        self._turn_task = asyncio.create_task(
            self._run_optimized_turn(text, lang, timing, speculative=False)
        )

    async def _handle_safety_match(
        self,
        text: str,
        lang: str,
        category: str,
        severity: str,
        response_key: str,
    ) -> None:
        await self._cancel_active_generation()
        await self.emit_flush_control()
        self._tts_cancel.clear()

        timing = self._new_timing(self.mode)
        timing.path = "safety"
        timing.t_endpoint_ms = self._last_t0_mono_ms or timing.t0_mono_ms
        timing.t_stt_final_ms = time.perf_counter() * 1000.0
        timing.t_useful_result_ms = timing.t_stt_final_ms
        timing.t_tts_start_ms = timing.t_stt_final_ms
        timing.t_tts_first_byte_ms = timing.t_stt_final_ms
        self._current_timing = timing

        safety_text, safety_pcm = self.audio_cache.get_safety(response_key, lang)
        await self._set_state("ESCALATED", f"safety:{category}")
        await self._on_control({"type": "assistant_text", "text": safety_text, "safety": True})
        await self.event_bus.emit(
            self.session_id,
            "transcript",
            {"role": "agent", "text": safety_text, "partial": False},
        )

        frame_bytes = int(self.config.sample_rate * 0.02) * 2
        for offset in range(0, len(safety_pcm), frame_bytes):
            if self._tts_cancel.is_set():
                break
            await self.deliver_audio_chunk(safety_pcm[offset : offset + frame_bytes])
            await asyncio.sleep(0)

        await self.metrics.finalize_and_emit(self.session_id, timing)

        packet = await self._call_escalate(
            reason=f"red_flag:{category}",
            urgency=severity,
            summary=f"Safety trigger ({category}) detected in caller utterance.",
            collected_fields={**self._collected_fields, "trigger_snippet": mask_text(text)},
        )
        await self.event_bus.emit(
            self.session_id,
            "escalation",
            {
                "handoff_id": getattr(packet, "handoff_id", ""),
                "reason": packet.reason,
                "urgency": packet.urgency,
                "status": getattr(packet, "status", "queued"),
                "summary": packet.summary,
                "collected_fields": packet.collected_fields,
                "last_5_turns": list(self._last_5_turns),
            },
        )
        self._bot_speaking = False

    async def _run_optimized_turn(
        self,
        text: str,
        lang: str,
        timing: TurnTimingState,
        *,
        speculative: bool,
    ) -> None:
        self._tts_cancel.clear()
        self._spoken_clauses.clear()
        my_gen = self._active_turn_gen
        rid = self._next_response_id()
        await self._on_control({"type": "response_start", "response_id": rid, "turn_id": timing.turn_id})
        splitter = ClauseSplitter()
        full_reply: list[str] = []
        filler_played = False

        async def _play_cached_filler(custom_phrase: str | None = None) -> None:
            nonlocal filler_played
            if filler_played or self._tts_cancel.is_set() or my_gen != self._active_turn_gen:
                return
            filler_played = True
            phrase, pcm = self.audio_cache.get_filler(lang)
            spoken_phrase = custom_phrase or phrase
            await self._on_control({"type": "assistant_text", "text": spoken_phrase, "filler": True, "response_id": rid})
            frame_bytes = int(self.config.sample_rate * 0.02) * 2
            for offset in range(0, len(pcm), frame_bytes):
                if self._tts_cancel.is_set() or rid != self._active_response_id:
                    break
                await self.deliver_audio_chunk(pcm[offset : offset + frame_bytes], response_id=rid)
                await asyncio.sleep(0)

        async def _filler_watchdog() -> None:
            await asyncio.sleep(self.config.filler_timeout_ms / 1000.0)
            if not timing.first_audio_sent and not self._tts_cancel.is_set() and my_gen == self._active_turn_gen:
                if not speculative or self._speculative_confirmed.is_set():
                    await _play_cached_filler()

        watchdog = asyncio.create_task(_filler_watchdog())
        agent_stream = self.agent.handle_turn(self.session_id, text, lang)
        try:
            timing.t_agent_start_ms = time.perf_counter() * 1000.0
            await self._set_state("thinking", "agent_turn")

            async for chunk in agent_stream:
                if self._tts_cancel.is_set() or my_gen != self._active_turn_gen:
                    break
                if chunk.kind in {"filler", "tool_wait"}:
                    if chunk.kind == "tool_wait" and timing.t_tool_start_ms is None:
                        timing.t_tool_start_ms = time.perf_counter() * 1000.0
                    if not speculative or self._speculative_confirmed.is_set():
                        await _play_cached_filler(chunk.text or None)
                    continue

                if timing.t_llm_first_token_ms is None:
                    timing.t_llm_first_token_ms = time.perf_counter() * 1000.0
                if timing.t_tool_start_ms is not None and timing.t_tool_end_ms is None:
                    timing.t_tool_end_ms = timing.t_llm_first_token_ms
                if timing.t_useful_result_ms is None:
                    timing.t_useful_result_ms = time.perf_counter() * 1000.0

                if speculative and not self._speculative_confirmed.is_set():
                    await self._speculative_confirmed.wait()

                if self._tts_cancel.is_set() or my_gen != self._active_turn_gen:
                    break

                full_reply.append(chunk.text)
                for clause in splitter.push(chunk.text + " "):
                    self._spoken_clauses.append(clause)
                    try:
                        await asyncio.wait_for(
                            self._speak_clause(clause, lang, timing, response_id=rid),
                            timeout=5.0,
                        )
                    except Exception:
                        pass

            trailing = splitter.flush()
            if trailing and not self._tts_cancel.is_set() and my_gen == self._active_turn_gen:
                if not speculative or self._speculative_confirmed.is_set():
                    self._spoken_clauses.append(trailing)
                    try:
                        await asyncio.wait_for(
                            self._speak_clause(trailing, lang, timing, response_id=rid),
                            timeout=5.0,
                        )
                    except Exception:
                        pass

            reply_text = " ".join(full_reply).strip()
            if reply_text and not self._tts_cancel.is_set() and my_gen == self._active_turn_gen:
                self._spoken_clauses.clear()
                await self.metrics.finalize_and_emit(self.session_id, timing)
                self._last_5_turns.append({"role": "agent", "text": mask_text(reply_text)})
                await self.event_bus.emit(
                    self.session_id,
                    "transcript",
                    {"role": "agent", "text": reply_text, "partial": False},
                )
                await self._on_control({"type": "assistant_text", "text": reply_text, "response_id": rid})
                await self._emit_agent_context()
        except asyncio.CancelledError:
            splitter.clear()
            raise
        finally:
            watchdog.cancel()
            aclose = getattr(agent_stream, "aclose", None)
            if callable(aclose):
                try:
                    await aclose()
                except Exception:
                    pass
            self._bot_speaking = False
            if self._turn_task is asyncio.current_task():
                self._turn_task = None
            await self._set_state("listening", "turn_complete")
            if self._proactive_queue and not self._caller_speaking:
                asyncio.create_task(self.flush_proactive_queue())

    async def _run_naive_turn(self, text: str, lang: str, timing: TurnTimingState) -> None:
        self._tts_cancel.clear()
        try:
            await asyncio.sleep(0.5)
            timing.t_agent_start_ms = time.perf_counter() * 1000.0
            await self._set_state("thinking", "naive_turn")

            collected: list[str] = []
            async for chunk in self.agent.handle_turn(self.session_id, text, lang):
                if self._tts_cancel.is_set():
                    return
                if chunk.kind == "tool_wait":
                    if timing.t_tool_start_ms is None:
                        timing.t_tool_start_ms = time.perf_counter() * 1000.0
                    continue
                if timing.t_llm_first_token_ms is None:
                    timing.t_llm_first_token_ms = time.perf_counter() * 1000.0
                if timing.t_tool_start_ms is not None and timing.t_tool_end_ms is None:
                    timing.t_tool_end_ms = timing.t_llm_first_token_ms
                if chunk.kind in {"speech", "final"}:
                    collected.append(chunk.text)

            full_text = " ".join(collected).strip()
            if not full_text or self._tts_cancel.is_set():
                return

            timing.t_useful_result_ms = time.perf_counter() * 1000.0
            timing.t_tts_start_ms = timing.t_useful_result_ms
            full_pcm = bytearray()
            async for pcm_chunk in self.tts.synthesize_stream(full_text, lang, self._tts_cancel):
                if self._tts_cancel.is_set():
                    return
                full_pcm.extend(pcm_chunk)
            timing.t_tts_first_byte_ms = time.perf_counter() * 1000.0

            await self._set_state("speaking", "naive_tts")
            frame_bytes = int(self.config.sample_rate * 0.02) * 2
            for offset in range(0, len(full_pcm), frame_bytes):
                if self._tts_cancel.is_set():
                    return
                await self.deliver_audio_chunk(bytes(full_pcm[offset : offset + frame_bytes]))
                await asyncio.sleep(0)

            self._last_5_turns.append({"role": "agent", "text": mask_text(full_text)})
            await self.event_bus.emit(
                self.session_id,
                "transcript",
                {"role": "agent", "text": full_text, "partial": False},
            )
            await self._on_control({"type": "assistant_text", "text": full_text})
            await self._emit_agent_context()
            await self.metrics.finalize_and_emit(self.session_id, timing)
        except asyncio.CancelledError:
            raise
        finally:
            self._bot_speaking = False
            await self._set_state("listening", "naive_complete")

    async def _emit_agent_context(self) -> None:
        getter = getattr(self.agent, "get_traces", None)
        if not callable(getter):
            return
        traces = getter(self.session_id)
        if not traces:
            return
        latest = traces[-1]
        await self._on_control(
            {
                "type": "context_update",
                "chips": latest.get("context_chips", []),
                "rules_checked": latest.get("rules_checked", []),
                "intent": (latest.get("interpretation") or {}).get("intent"),
            }
        )

    async def _speak_clause(
        self, clause: str, lang: str, timing: TurnTimingState, *, response_id: str | None = None
    ) -> None:
        if self._tts_cancel.is_set():
            return
        if response_id is not None and response_id != self._active_response_id:
            return
        if timing.t_tts_start_ms is None:
            timing.t_tts_start_ms = time.perf_counter() * 1000.0
        await self._set_state("speaking", "clause_tts")

        async for pcm_chunk in self.tts.synthesize_stream(clause, lang, self._tts_cancel):
            if self._tts_cancel.is_set() or (response_id is not None and response_id != self._active_response_id):
                break
            if timing.t_tts_first_byte_ms is None:
                timing.t_tts_first_byte_ms = time.perf_counter() * 1000.0
            await self._outbound.process_frame(
                TTSAudioRawFrame(audio=pcm_chunk, sample_rate=self.config.sample_rate, num_channels=1),
                FrameDirection.DOWNSTREAM,
            )

    def _new_timing(self, mode: VoiceMode) -> TurnTimingState:
        self._turn_counter += 1
        turn_id = f"turn-{self._turn_counter}-{uuid.uuid4().hex[:6]}"
        t0 = self._last_t0_mono_ms or (time.perf_counter() * 1000.0)
        timing = TurnTimingState(
            turn_id=turn_id,
            mode=mode,
            t0_mono_ms=t0,
            t0_client_ms=self._last_t0_client_ms,
        )
        self._timing_by_turn[turn_id] = timing
        return timing

    async def _cancel_active_generation(self) -> None:
        self._tts_cancel.set()
        for task_attr in ("_turn_task", "_speculative_task"):
            task: asyncio.Task[None] | None = getattr(self, task_attr)
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            setattr(self, task_attr, None)

    async def _set_state(self, new_state: str, reason: str) -> None:
        prev = self._state
        if prev == new_state:
            return
        self._state = new_state
        await self.event_bus.emit(
            self.session_id,
            "state_change",
            {"from": prev, "to": new_state, "reason": reason},
        )
        await self._on_control({"type": "state", "state": new_state, "reason": reason})
