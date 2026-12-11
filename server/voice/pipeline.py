"""Pipecat-based voice pipeline with safety-first gating, speculative start,
clause-level TTS, pre-synthesized fillers/safety audio, barge-in, and naive mode.
"""

from __future__ import annotations

import asyncio
import difflib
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

from .audio_cache import AudioCache
from .clause_buffer import ClauseSplitter
from .config import VoiceConfig, VoiceMode
from .metrics import TurnMetricsCollector, TurnTimingState
from .providers.base import STTEvent, STTProvider, TTSProvider
from .stubs.escalation_stub import mask_pii_text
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
            self._session.mark_vad_speech_end()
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
        """Toggle optimized vs naive mode for this session."""
        self.mode = mode
        await self._on_control({"type": "mode_changed", "mode": mode})

    async def push_audio(self, pcm16: bytes) -> None:
        """Feed incoming browser PCM16 frame into the Pipecat pipeline."""
        await self._task.queue_frame(
            InputAudioRawFrame(audio=pcm16, sample_rate=self.config.sample_rate, num_channels=1)
        )

    async def inject_text_turn(self, text: str, *, lang: str = "en", t0_client_ms: float | None = None) -> None:
        """Helper for mic-free / automated testing via STT mock injection."""
        self.mark_vad_speech_end(t0_client_ms=t0_client_ms)
        await self.stt.inject_transcript(text, partial=False, lang=lang)

    def mark_vad_speech_end(self, *, t0_client_ms: float | None = None) -> None:
        """Anchor t0 when caller VAD indicates speech ended."""
        self._last_t0_mono_ms = time.perf_counter() * 1000.0
        self._last_t0_client_ms = t0_client_ms
        if self._current_timing is not None and not self._current_timing.first_audio_sent:
            self._current_timing.t_endpoint_ms = self._last_t0_mono_ms

    async def record_client_audio_played(self, turn_id: str, t_audio_client_ms: float) -> None:
        """Update turn_metrics with client-measured t_audio (first frame rendered)."""
        timing = self._timing_by_turn.get(turn_id)
        if timing is None:
            return
        timing.t_client_first_audio_ms = t_audio_client_ms
        await self.metrics.finalize_and_emit(self.session_id, timing)

    async def trigger_barge_in(self, *, reason: str = "caller_speech") -> None:
        """Immediately stop TTS/agent generation and flush client audio buffer (<= 100 ms)."""
        was_speaking = self._bot_speaking or self._turn_task is not None or self._speculative_task is not None
        await self._cancel_active_generation()
        await self.emit_flush_control()
        if was_speaking:
            await self._set_state("listening", f"barge_in:{reason}")

    async def handle_talk_to_person(self) -> None:
        """Explicit user request to speak with human staff."""
        await self.trigger_barge_in(reason="talk_to_person")
        summary = "Caller requested direct transfer to hospital staff."
        packet = await self.escalator.escalate_to_staff(
            self.session_id,
            reason="caller_requested_human",
            urgency="urgent",
            summary=summary,
            collected_fields=self._collected_fields,
        )
        await self.event_bus.emit(
            self.session_id,
            "escalation",
            {
                "reason": packet.reason,
                "urgency": packet.urgency,
                "summary": packet.summary,
                "collected_fields": packet.collected_fields,
                "last_5_turns": list(self._last_5_turns),
            },
        )
        msg = "Connecting you to our reception desk right now. Please stay on the line."
        await self.say_proactive(msg)

    async def say_proactive(self, text: str) -> None:
        """Speak text mid-call (e.g., from payment webhook confirmation)."""
        if not text.strip():
            return
        self._tts_cancel.clear()
        self._bot_speaking = True
        await self._set_state("speaking", "proactive")
        await self.event_bus.emit(
            self.session_id,
            "transcript",
            {"role": "assistant", "text": text, "partial": False},
        )
        await self._on_control({"type": "assistant_text", "text": text, "proactive": True})
        async for chunk in self.tts.synthesize_stream(text, "en", self._tts_cancel):
            if self._tts_cancel.is_set():
                break
            await self._on_audio(chunk, None, False)
        self._bot_speaking = False
        await self._set_state("listening", "proactive_done")

    async def emit_flush_control(self) -> None:
        """Instruct browser playback buffer to flush immediately."""
        self._bot_speaking = False
        await self._on_control({"type": "flush_audio", "ts": time.time()})

    async def send_control(self, payload: dict[str, Any]) -> None:
        await self._on_control(payload)

    async def deliver_audio_chunk(self, pcm16: bytes) -> None:
        """Send raw PCM16 frame to browser and stamp first-audio server time."""
        if self._tts_cancel.is_set():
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
        """Read streaming STTEvent objects and push Pipecat transcription frames."""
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

    async def on_interim_transcript(self, text: str, lang: str) -> None:
        """Process partial transcript: safety.check FIRST, then speculative start (optimized only)."""
        await self.event_bus.emit(
            self.session_id,
            "transcript",
            {"role": "user", "text": text, "partial": True},
        )
        await self._on_control({"type": "transcript", "role": "user", "text": text, "partial": True})

        # 1. Safety gate FIRST on every partial
        red_flag = self.safety.check(text, lang)
        if red_flag.matched:
            if not self._safety_triggered_turn:
                self._safety_triggered_turn = True
                await self._handle_safety_match(text, lang, red_flag.category or "emergency", red_flag.severity or "emergency", red_flag.response_key)
            return

        if self.mode == "naive" or self._safety_triggered_turn:
            return

        # 2. Speculative start only on stable partials (repeated across ticks or >= min_words + 2)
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
        """Process final transcript: safety.check FIRST, then confirm/restart or run naive mode."""
        now_ms = time.perf_counter() * 1000.0
        await self.event_bus.emit(
            self.session_id,
            "transcript",
            {"role": "user", "text": text, "partial": False},
        )
        await self._on_control({"type": "transcript", "role": "user", "text": text, "partial": False})
        self._last_5_turns.append({"role": "user", "text": mask_pii_text(text)})

        # 1. Safety gate FIRST on final transcript
        red_flag = self.safety.check(text, lang)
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

        # 2. Naive mode: wait for full agent + full TTS before sending first audio
        if self.mode == "naive":
            await self._cancel_active_generation()
            timing = self._new_timing("naive")
            timing.t_endpoint_ms = self._last_t0_mono_ms or timing.t0_mono_ms
            timing.t_stt_final_ms = now_ms
            self._current_timing = timing
            self._turn_task = asyncio.create_task(self._run_naive_turn(text, lang, timing))
            return

        # 3. Optimized mode: promote speculative task if close, else cancel & restart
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
            # Material diff -> cancel speculative execution and restart cleanly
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
        """Deterministic safety escalation path (<500 ms to first audio, bypasses LLM)."""
        await self._cancel_active_generation()
        await self.emit_flush_control()
        self._tts_cancel.clear()

        timing = self._new_timing(self.mode)
        timing.path = "safety"
        timing.t_endpoint_ms = self._last_t0_mono_ms or timing.t0_mono_ms
        timing.t_stt_final_ms = time.perf_counter() * 1000.0
        timing.t_tts_start_ms = timing.t_stt_final_ms
        timing.t_tts_first_byte_ms = timing.t_stt_final_ms
        self._current_timing = timing

        safety_text, safety_pcm = self.audio_cache.get_safety(response_key, lang)
        await self._set_state("escalating", f"safety:{category}")
        await self._on_control({"type": "assistant_text", "text": safety_text, "safety": True})
        await self.event_bus.emit(
            self.session_id,
            "transcript",
            {"role": "assistant", "text": safety_text, "partial": False},
        )

        # Stream pre-synthesized safety PCM immediately in 20 ms chunks
        frame_bytes = int(self.config.sample_rate * 0.02) * 2
        for offset in range(0, len(safety_pcm), frame_bytes):
            if self._tts_cancel.is_set():
                break
            await self.deliver_audio_chunk(safety_pcm[offset : offset + frame_bytes])
            await asyncio.sleep(0)

        await self.metrics.finalize_and_emit(self.session_id, timing)

        packet = await self.escalator.escalate_to_staff(
            self.session_id,
            reason=f"red_flag:{category}",
            urgency=severity,
            summary=f"Safety trigger ({category}) detected in caller utterance.",
            collected_fields={**self._collected_fields, "trigger_snippet": mask_pii_text(text)},
        )
        await self.event_bus.emit(
            self.session_id,
            "escalation",
            {
                "reason": packet.reason,
                "urgency": packet.urgency,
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
        """Stream agent chunks with clause-level TTS and cached filler fallback."""
        self._tts_cancel.clear()
        splitter = ClauseSplitter()
        full_reply: list[str] = []
        filler_played = False

        async def _play_cached_filler() -> None:
            nonlocal filler_played
            if filler_played or self._tts_cancel.is_set():
                return
            filler_played = True
            phrase, pcm = self.audio_cache.get_filler(lang)
            await self._on_control({"type": "assistant_text", "text": phrase, "filler": True})
            frame_bytes = int(self.config.sample_rate * 0.02) * 2
            for offset in range(0, len(pcm), frame_bytes):
                if self._tts_cancel.is_set():
                    break
                await self.deliver_audio_chunk(pcm[offset : offset + frame_bytes])
                await asyncio.sleep(0)

        async def _filler_watchdog() -> None:
            await asyncio.sleep(self.config.filler_timeout_ms / 1000.0)
            if not timing.first_audio_sent and not self._tts_cancel.is_set():
                if not speculative or self._speculative_confirmed.is_set():
                    await _play_cached_filler()

        watchdog = asyncio.create_task(_filler_watchdog())
        agent_stream = self.agent.handle_turn(self.session_id, text, lang)
        try:
            timing.t_agent_start_ms = time.perf_counter() * 1000.0
            await self._set_state("thinking", "agent_turn")

            async for chunk in agent_stream:
                if self._tts_cancel.is_set():
                    break
                if chunk.kind in {"filler", "tool_wait"}:
                    if chunk.kind == "tool_wait" and timing.t_tool_start_ms is None:
                        timing.t_tool_start_ms = time.perf_counter() * 1000.0
                    if not speculative or self._speculative_confirmed.is_set():
                        await _play_cached_filler()
                    continue

                if timing.t_llm_first_token_ms is None:
                    timing.t_llm_first_token_ms = time.perf_counter() * 1000.0
                if timing.t_tool_start_ms is not None and timing.t_tool_end_ms is None:
                    timing.t_tool_end_ms = timing.t_llm_first_token_ms

                # If speculative, wait briefly for final confirmation before speaking real words
                if speculative and not self._speculative_confirmed.is_set():
                    await self._speculative_confirmed.wait()

                full_reply.append(chunk.text)
                for clause in splitter.push(chunk.text + " "):
                    await self._speak_clause(clause, lang, timing)

            trailing = splitter.flush()
            if trailing and not self._tts_cancel.is_set():
                if not speculative or self._speculative_confirmed.is_set():
                    await self._speak_clause(trailing, lang, timing)

            reply_text = " ".join(full_reply).strip()
            if reply_text and not self._tts_cancel.is_set():
                self._last_5_turns.append({"role": "assistant", "text": mask_pii_text(reply_text)})
                await self.event_bus.emit(
                    self.session_id,
                    "transcript",
                    {"role": "assistant", "text": reply_text, "partial": False},
                )
                await self._on_control({"type": "assistant_text", "text": reply_text})
                await self.metrics.finalize_and_emit(self.session_id, timing)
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
            await self._set_state("listening", "turn_complete")

    async def _run_naive_turn(self, text: str, lang: str, timing: TurnTimingState) -> None:
        """Unoptimized baseline: wait for full agent response, then full TTS synthesis."""
        self._tts_cancel.clear()
        try:
            # Naive conservative endpointing delay (~500 ms extra wait vs tuned 280 ms)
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
                    continue  # Naive mode ignores fillers and stays silent while tools run
                if timing.t_llm_first_token_ms is None:
                    timing.t_llm_first_token_ms = time.perf_counter() * 1000.0
                if timing.t_tool_start_ms is not None and timing.t_tool_end_ms is None:
                    timing.t_tool_end_ms = timing.t_llm_first_token_ms
                if chunk.kind in {"speech", "final"}:
                    collected.append(chunk.text)

            full_text = " ".join(collected).strip()
            if not full_text or self._tts_cancel.is_set():
                return

            # Full-utterance TTS synthesis (buffer ALL audio before sending byte 1)
            timing.t_tts_start_ms = time.perf_counter() * 1000.0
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

            self._last_5_turns.append({"role": "assistant", "text": mask_pii_text(full_text)})
            await self.event_bus.emit(
                self.session_id,
                "transcript",
                {"role": "assistant", "text": full_text, "partial": False},
            )
            await self._on_control({"type": "assistant_text", "text": full_text})
            await self.metrics.finalize_and_emit(self.session_id, timing)
        except asyncio.CancelledError:
            raise
        finally:
            self._bot_speaking = False
            await self._set_state("listening", "naive_complete")

    async def _speak_clause(self, clause: str, lang: str, timing: TurnTimingState) -> None:
        if self._tts_cancel.is_set():
            return
        if timing.t_tts_start_ms is None:
            timing.t_tts_start_ms = time.perf_counter() * 1000.0
        await self._set_state("speaking", "clause_tts")

        async for pcm_chunk in self.tts.synthesize_stream(clause, lang, self._tts_cancel):
            if self._tts_cancel.is_set():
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
