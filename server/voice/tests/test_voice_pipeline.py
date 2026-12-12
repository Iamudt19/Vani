"""End-to-end and unit tests for /server/voice meeting all DONE WHEN criteria."""

from __future__ import annotations

import asyncio
import statistics
import time
from typing import Any, AsyncIterator

import pytest
from fastapi.testclient import TestClient

from server.voice.app import app
from server.voice.audio_cache import AudioCache
from server.voice.clause_buffer import ClauseSplitter
from server.voice.config import VoiceConfig
from server.voice.metrics import TurnMetricsCollector
from server.voice.pipeline import VoiceSession
from server.voice.proactive import get_session_registry, say_proactive
from server.voice.providers.mock_providers import MockSTTProvider, MockTTSProvider
from server.voice.stubs import (
    AgentChunk,
    StubAgentConfig,
    StubAgentHandler,
    StubEventBus,
    StubSafetyChecker,
    StubStaffEscalator,
)


class SpyAgent:
    """Tracks whether agent.handle_turn was called or cancelled."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.cancelled = 0

    async def handle_turn(
        self, session_id: str, text: str, lang: str = "en"
    ) -> AsyncIterator[AgentChunk]:
        _ = (session_id, lang)
        self.calls.append(text)
        try:
            await asyncio.sleep(0.06)
            yield AgentChunk(kind="speech", text="Dr. Sharma is available tomorrow at 10 AM,")
            await asyncio.sleep(0.06)
            yield AgentChunk(kind="final", text="would you like me to confirm that slot?")
        except (asyncio.CancelledError, GeneratorExit):
            self.cancelled += 1
            raise


async def _make_session(
    *,
    mode: str = "optimized",
    agent: Any | None = None,
    ttfb_ms: float = 70.0,
) -> tuple[VoiceSession, list[bytes], list[dict[str, Any]], StubEventBus, TurnMetricsCollector, StubStaffEscalator]:
    cfg = VoiceConfig(
        mode="naive" if mode == "naive" else "optimized",
        endpoint_ms=280.0,
        filler_timeout_ms=450.0,
        speculative_min_words=3,
    )
    bus = StubEventBus()
    metrics = TurnMetricsCollector(bus)
    escalator = StubStaffEscalator()
    cache = AudioCache(sample_rate=16000)
    await cache.warm()

    audio_chunks: list[bytes] = []
    controls: list[dict[str, Any]] = []

    async def on_audio(pcm: bytes, turn_id: str | None, is_first: bool) -> None:
        _ = (turn_id, is_first)
        audio_chunks.append(pcm)

    async def on_control(payload: dict[str, Any]) -> None:
        controls.append(payload)

    session = VoiceSession(
        session_id=f"test-{mode}",
        config=cfg,
        stt=MockSTTProvider(endpoint_ms=280.0, chunk_delay_ms=15.0),
        tts=MockTTSProvider(ttfb_ms=ttfb_ms),
        safety=StubSafetyChecker(),
        agent=agent or StubAgentHandler(StubAgentConfig(ttft_ms=140.0, inter_clause_ms=50.0, tool_wait_ms=600.0)),
        escalator=escalator,
        event_bus=bus,
        metrics=metrics,
        audio_cache=cache,
        on_audio=on_audio,
        on_control=on_control,
    )
    await session.start()
    return session, audio_chunks, controls, bus, metrics, escalator


def test_clause_splitter_flushes_at_comma_and_sentence() -> None:
    splitter = ClauseSplitter(min_clause_chars=12)
    assert splitter.push("Hello") == []
    clauses = splitter.push(" there, how can I help you today? Sure")
    assert clauses == ["Hello there,", "how can I help you today?"]
    assert splitter.flush() == "Sure"


def test_safety_path_bypasses_llm_under_500ms() -> None:
    async def run() -> None:
        spy = SpyAgent()
        session, audio, controls, bus, metrics, escalator = await _make_session(agent=spy)
        try:
            t0 = time.perf_counter()
            await session.inject_text_turn("I have severe chest pain right now", lang="en")
            # Wait for audio & escalation
            for _ in range(50):
                if audio and escalator.packets:
                    break
                await asyncio.sleep(0.01)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            assert spy.calls == [], "Safety match must bypass LLM agent completely"
            assert audio, "Pre-synthesized safety audio must play"
            assert elapsed_ms < 500.0, f"Safety path took {elapsed_ms:.1f} ms (>= 500 ms)"
            assert escalator.packets and escalator.packets[0].reason == "red_flag:cardiac"
            assert any(e.type == "escalation" for e in bus.history)
            assert any(c.get("safety") for c in controls)
            turn_recs = metrics.records
            assert turn_recs and turn_recs[-1]["path"] == "safety"
        finally:
            await session.close()

    asyncio.run(run())


def test_speculative_start_and_material_diff_restart() -> None:
    async def run() -> None:
        spy = SpyAgent()
        session, audio, _controls, _bus, _metrics, _esc = await _make_session(agent=spy)
        try:
            # Repeated stable partial triggers speculative agent run
            await session.stt.inject_transcript("I want to book appointment", partial=True, lang="en")
            await session.stt.inject_transcript("I want to book appointment", partial=True, lang="en")
            for _ in range(40):
                if len(spy.calls) == 1:
                    break
                await asyncio.sleep(0.01)
            assert len(spy.calls) == 1

            # Materially different final cancels speculative run and restarts
            await session.stt.inject_transcript("Actually cancel my surgery tomorrow morning", partial=False, lang="en")
            for _ in range(50):
                if len(spy.calls) >= 2 and audio:
                    break
                await asyncio.sleep(0.02)

            assert spy.cancelled >= 1
            assert len(spy.calls) == 2
        finally:
            await session.close()

    asyncio.run(run())


def test_barge_in_flushes_audio_within_100ms() -> None:
    async def run() -> None:
        session, _audio, controls, _bus, _metrics, _esc = await _make_session()
        try:
            await session.inject_text_turn("Can I book a general ward bed today?", lang="en")
            await asyncio.sleep(0.18)  # Let filler/TTS begin
            t0 = time.perf_counter()
            await session.trigger_barge_in(reason="caller_speech")
            flush_ms = (time.perf_counter() - t0) * 1000.0

            assert flush_ms <= 100.0, f"Barge-in flush took {flush_ms:.2f} ms"
            assert any(c.get("type") == "flush_audio" for c in controls)
        finally:
            await session.close()

    asyncio.run(run())


def test_20_turns_p50_under_1200ms_and_naive_is_3x_slower() -> None:
    async def run() -> None:
        # 1. Optimized mode: 20 consecutive turns across EN & Hinglish booking/rescheduling
        opt_session, opt_audio, _c, _b, opt_metrics, _e = await _make_session(mode="optimized", ttfb_ms=75.0)
        prompts = [
            ("Hello, I want to book an appointment", "en"),
            ("Do you have a slot tomorrow morning?", "en"),
            ("Haan, Dr. Sharma ke saath kal slot chahiye", "hi"),
            ("Please check if a bed is available", "en"),
        ]
        try:
            for i in range(20):
                text, lang = prompts[i % len(prompts)]
                prev_len = len(opt_metrics.records)
                await opt_session.inject_text_turn(text, lang=lang)
                for _ in range(200):
                    if len(opt_metrics.records) > prev_len:
                        break
                    await asyncio.sleep(0.01)
                assert len(opt_metrics.records) > prev_len, f"Turn {i} did not emit metrics"
            assert opt_audio
        finally:
            await opt_session.close()

        opt_summary = opt_metrics.summary()
        assert opt_summary["optimized"]["count"] == 20
        assert opt_summary["optimized"]["p50_ms"] <= 1200.0, f"p50 was {opt_summary['optimized']['p50_ms']} ms"

        # 2. Naive mode comparison on the same booking/tool prompt
        naive_session, _na, _nc, _nb, naive_metrics, _ne = await _make_session(mode="naive", ttfb_ms=75.0)
        try:
            for _ in range(3):
                prev_len = len(naive_metrics.records)
                await naive_session.inject_text_turn("Hello, I want to book an appointment", lang="en")
                for _ in range(300):
                    if len(naive_metrics.records) > prev_len:
                        break
                    await asyncio.sleep(0.01)
        finally:
            await naive_session.close()

        naive_p50 = naive_metrics.summary()["naive"]["p50_ms"]
        opt_p50 = opt_summary["optimized"]["p50_ms"]
        assert naive_p50 >= opt_p50 * 3.0, f"Expected naive ({naive_p50} ms) >= 3x optimized ({opt_p50} ms)"

    asyncio.run(run())


def test_proactive_speech_and_pii_masking_over_websocket() -> None:
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["ok"] is True

        with client.websocket_connect("/ws/call/sess-proactive") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "session_ready"
            assert get_session_registry().get("sess-proactive") is not None

            # Trigger text turn containing a phone number (must be masked in events)
            ws.send_json(
                {
                    "type": "text_turn",
                    "text": "My phone number is 9876543210 please register me",
                    "lang": "en",
                    "t0_ms": 1000.0,
                }
            )

            got_audio = False
            saw_turn = False
            for _ in range(120):
                msg = ws.receive()
                if msg.get("bytes"):
                    got_audio = True
                elif msg.get("text") and "please register me" in msg["text"]:
                    saw_turn = True
                if got_audio and saw_turn:
                    break
            assert got_audio and saw_turn

            # Call say_proactive mid-call via HTTP webhook endpoint
            res = client.post(
                "/api/voice/proactive",
                json={"session_id": "sess-proactive", "text": "Payment received! Your slot is confirmed."},
            )
            assert res.status_code == 200
            assert res.json()["ok"] is True

            # Verify PII phone number is masked in emitted dashboard events
            from server.voice.app import runtime

            serialized_events = [str(env.to_dict()) for env in runtime.event_bus.history]
            assert any("***" in s and "3210" in s for s in serialized_events)
            assert all("9876543210" not in s for s in serialized_events)

            # Verify say_proactive Python function directly as well
            assert asyncio.run(say_proactive("nonexistent", "hello")) is False
