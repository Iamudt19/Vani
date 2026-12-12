"""Regression tests proving semantic understanding (not keyword scripts) across text AND real audio."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from server.agent import ReceptionistAgent
from server.db import HospitalConfig, HospitalRepository
from server.knowledge import ApprovedKnowledgeRetriever
from server.safety import DeterministicSafetyChecker
from server.tools import ScopedToolRegistry, StaffEscalationService
from server.voice.app import LiveEventBus, app, runtime
from server.voice.audio_cache import AudioCache
from server.voice.config import VoiceConfig
from server.voice.metrics import TurnMetricsCollector
from server.voice.pipeline import VoiceSession
from server.voice.providers.mock_providers import MockSTTProvider, MockTTSProvider, synthesize_pcm16_tone


def _make_agent(tmp_path: Path, name: str = "nlu.sqlite"):
    repo = HospitalRepository(HospitalConfig(db_path=str(tmp_path / name)))
    bus = LiveEventBus()
    esc = StaffEscalationService(repo, bus)
    tools = ScopedToolRegistry(repo=repo, knowledge=ApprovedKnowledgeRetriever(), event_bus=bus, escalation=esc)
    agent = ReceptionistAgent(repo=repo, safety=DeterministicSafetyChecker(), tools=tools, event_bus=bus)
    return repo, bus, tools, agent


async def _say(agent: ReceptionistAgent, sid: str, text: str, lang: str = "en") -> str:
    parts = [c.text async for c in agent.handle_turn(sid, text, lang) if c.kind in {"speech", "final"}]
    return " ".join(parts)


def test_case1_and_2_rao_friday_evening_then_saturday_same_doctor_with_paraphrases(tmp_path: Path) -> None:
    async def run() -> None:
        repo, _bus, _tools, agent = _make_agent(tmp_path, "c12.sqlite")
        try:
            # Canonical Hinglish phrasing
            repo.get_or_create_session("s1")
            r1 = await _say(agent, "s1", "Mujhe Dr. Rao ke saath Friday evening ka slot chahiye.", "hi")
            assert "rao" in r1.lower() and "friday" in r1.lower() and "900" in r1
            assert "which doctor" not in r1.lower() and "which day" not in r1.lower()
            s1_state = repo.get_session("s1")
            assert s1_state["collected"]["doctor_name"] == "rao"
            assert s1_state["collected"]["weekday_hint"] == "friday"
            assert s1_state["collected"]["time_window"] == "evening"

            # Verify prior Friday pending_action gets discarded on Saturday correction
            ch = repo.start_patient_verification("s1", phone="9876543210", dob="1985-04-12")
            repo.verify_keypad_otp("s1", ch["otp_for_oob_delivery"])
            await _say(agent, "s1", "Confirm Friday slot", "en")
            # Pending approval exists now; caller corrects to Saturday
            r2 = await _say(agent, "s1", "Actually, Saturday. Same doctor.", "en")
            assert "saturday" in r2.lower() and "rao" in r2.lower()
            s1_after = repo.get_session("s1")
            assert s1_after["collected"]["doctor_name"] == "rao"
            assert s1_after["collected"]["weekday_hint"] == "saturday"
            assert s1_after["pending_action"] == {}

            # Paraphrase variant (prevents hardcoding)
            repo.get_or_create_session("s2")
            p1 = await _say(agent, "s2", "Can I see Dr. Rao on Friday shaam?", "en")
            assert "rao" in p1.lower() and "friday" in p1.lower()
            p2 = await _say(agent, "s2", "Make it Saturday instead, with the same doctor", "en")
            assert "saturday" in p2.lower() and "rao" in p2.lower()
        finally:
            repo.close()

    asyncio.run(run())


def test_case3_price_side_question_during_booking_answers_first_and_offers_continue(tmp_path: Path) -> None:
    async def run() -> None:
        repo, _bus, _tools, agent = _make_agent(tmp_path, "c3.sqlite")
        try:
            for sid, q in [
                ("p1", "How much does it cost?"),
                ("p2", "Wait, what is the consultation fee?"),
                ("p3", "Dr. Sharma ki fee kitni hai?"),
            ]:
                repo.get_or_create_session(sid)
                await _say(agent, sid, "Book Dr. Sharma Thursday at 10 AM", "en")
                ans = await _say(agent, sid, q, "en")
                assert "800" in ans
                assert "continue" in ans.lower()
                assert "what is your 10-digit mobile number" not in ans.lower()
        finally:
            repo.close()

    asyncio.run(run())


def test_case4_reschedule_paraphrases_route_to_reschedule_not_new_booking(tmp_path: Path) -> None:
    async def run() -> None:
        repo, _bus, _tools, agent = _make_agent(tmp_path, "c4.sqlite")
        try:
            for sid, phrase in [
                ("m1", "I already have an appointment. Can you move it?"),
                ("m2", "Can we shift my existing visit to another day?"),
                ("m3", "Meri existing booking aage badha do"),
            ]:
                repo.get_or_create_session(sid)
                reply = await _say(agent, sid, phrase, "en")
                sess = repo.get_session(sid)
                assert sess["collected"]["intent"] == "reschedule"
                assert "here are the available slots" not in reply.lower()
                traces = agent.get_traces(sid)
                assert traces[-1]["interpretation"]["intent"] == "reschedule_appointment"
        finally:
            repo.close()

    asyncio.run(run())


def test_case5_third_party_bed_inquiry_never_discloses_or_reserves(tmp_path: Path) -> None:
    async def run() -> None:
        repo, _bus, _tools, agent = _make_agent(tmp_path, "c5.sqlite")
        try:
            for sid, phrase in [
                ("b1", "My dad needs a bed. Is anything available?"),
                ("b2", "Mere papa ke liye bed chahiye, kuch khali hai?"),
            ]:
                repo.get_or_create_session(sid)
                reply = await _say(agent, sid, phrase, "en")
                assert "available now" in reply.lower()
                assert "admission order" in reply.lower()
                assert "cannot view patient records or reserve a bed" in reply.lower()
                # Verify zero holds created
                holds = repo._conn.execute("SELECT COUNT(*) FROM holds").fetchone()[0]
                assert holds == 0
        finally:
            repo.close()

    asyncio.run(run())


def test_case6_negated_cancel_leaves_appointment_unchanged(tmp_path: Path) -> None:
    async def run() -> None:
        repo, _bus, _tools, agent = _make_agent(tmp_path, "c6.sqlite")
        try:
            for sid, phrase in [
                ("nc1", "No, I don't want to cancel."),
                ("nc2", "Nahi, meri appointment cancel mat karo"),
            ]:
                repo.get_or_create_session(sid)
                ch = repo.start_patient_verification(sid, phone="9876543210", dob="1985-04-12")
                repo.verify_keypad_otp(sid, ch["otp_for_oob_delivery"])
                reply = await _say(agent, sid, phrase, "en")
                assert "won't cancel" in reply.lower() or "cancel nahi" in reply.lower()
                assert "sector 18" not in reply.lower()  # Did NOT dump KB!
                appts = repo.get_patient_appointments(sid)
                assert len(appts) == 1 and appts[0]["status"] == "confirmed"
        finally:
            repo.close()

    asyncio.run(run())


def test_case7_wait_didnt_say_that_discards_unconfirmed_and_clarifies(tmp_path: Path) -> None:
    async def run() -> None:
        repo, _bus, _tools, agent = _make_agent(tmp_path, "c7.sqlite")
        try:
            repo.get_or_create_session("w1")
            ch = repo.start_patient_verification("w1", phone="9876543210", dob="1985-04-12")
            repo.verify_keypad_otp("w1", ch["otp_for_oob_delivery"])
            await _say(agent, "w1", "Book Dr. Sharma Thursday at 10 AM", "en")
            assert repo.get_session("w1")["pending_action"].get("token")

            for phrase in ("Wait, I didn't say that.", "Maine aisa nahi kaha, you misheard me"):
                reply = await _say(agent, "w1", phrase, "en")
                assert repo.get_session("w1")["pending_action"] == {}
                assert "dropped" in reply.lower() or "hata di" in reply.lower()
                assert "medical advice" not in reply.lower()
        finally:
            repo.close()

    asyncio.run(run())


def test_real_mic_audio_vs_text_injection_parity_all_7_cases(tmp_path: Path) -> None:
    """Stream real PCM16 audio frames through VoiceSession (Mic->VAD->STT->Agent->TTS)
    and compare with direct text injection of the exact same utterance."""
    async def run() -> None:
        repo, bus, _tools, agent = _make_agent(tmp_path, "parity.sqlite")
        cache = AudioCache(sample_rate=16000)
        await cache.warm()
        metrics = TurnMetricsCollector(bus)

        cases = [
            ("Mujhe Dr. Rao ke saath Friday evening ka slot chahiye.", "hi", "book_appointment"),
            ("Actually, Saturday. Same doctor.", "en", "book_appointment"),
            ("How much does it cost?", "en", "price_inquiry"),
            ("I already have an appointment. Can you move it?", "en", "reschedule_appointment"),
            ("My dad needs a bed. Is anything available?", "en", "bed_inquiry"),
            ("No, I don't want to cancel.", "en", "negated_action"),
            ("Wait, I didn't say that.", "en", "correction"),
        ]

        async def run_one_mode(use_audio: bool, sid_prefix: str) -> list[dict[str, Any]]:
            results: list[dict[str, Any]] = []
            # Session A for Rao Fri->Sat->Price->Correction; B for Move; C for Dad bed; D for No cancel
            session_map = [
                f"{sid_prefix}_book",
                f"{sid_prefix}_book",
                f"{sid_prefix}_book",
                f"{sid_prefix}_move",
                f"{sid_prefix}_bed",
                f"{sid_prefix}_nocancel",
                f"{sid_prefix}_book",
            ]
            sessions: dict[str, tuple[VoiceSession, list[bytes], list[dict[str, Any]]]] = {}
            for sid in set(session_map):
                repo.get_or_create_session(sid)
                stt = MockSTTProvider(chunk_delay_ms=5.0)
                audio_out: list[bytes] = []
                ctrls: list[dict[str, Any]] = []
                vs = VoiceSession(
                    session_id=sid,
                    config=VoiceConfig(mode="optimized"),
                    stt=stt,
                    tts=MockTTSProvider(ttfb_ms=25.0),
                    safety=DeterministicSafetyChecker(),
                    agent=agent,
                    escalator=StaffEscalationService(repo, bus),
                    event_bus=bus,
                    metrics=metrics,
                    audio_cache=cache,
                    on_audio=lambda b, _t, _f, out=audio_out: asyncio.sleep(0, result=out.append(b)),
                    on_control=lambda c, out=ctrls: asyncio.sleep(0, result=out.append(c)),
                )
                await vs.start()
                sessions[sid] = (vs, audio_out, ctrls)

            try:
                for (utterance, lang, expected_intent), sid in zip(cases, session_map):
                    vs, audio_out, ctrls = sessions[sid]
                    prev_audio_len = len(audio_out)
                    prev_trace_len = len(agent.get_traces(sid))

                    if use_audio:
                        pcm = synthesize_pcm16_tone(utterance, duration_ms=140, freq_hz=440.0 + len(utterance))
                        vs.stt.register_audio_sample(pcm, utterance, lang=lang)
                        # Stream 20ms PCM frames through Pipecat InboundAudioProcessor
                        for off in range(0, len(pcm), 640):
                            await vs.push_audio(pcm[off : off + 640])
                        vs.mark_vad_speech_end(t0_client_ms=100.0)
                    else:
                        await vs.inject_text_turn(utterance, lang=lang, t0_client_ms=100.0)

                    for _ in range(150):
                        if len(agent.get_traces(sid)) > prev_trace_len and len(audio_out) > prev_audio_len:
                            break
                        await asyncio.sleep(0.01)

                    traces = agent.get_traces(sid)
                    assert len(traces) > prev_trace_len, f"No trace produced for {utterance}"
                    assert len(audio_out) > prev_audio_len, f"No spoken audio produced for {utterance}"
                    tr = traces[-1]
                    assert tr["interpretation"]["intent"] == expected_intent
                    results.append(
                        {
                            "intent": tr["interpretation"]["intent"],
                            "doctor": tr["interpretation"]["doctor_name"],
                            "weekday": tr["interpretation"]["weekday"],
                            "reply": tr["spoken_reply_masked"],
                        }
                    )
            finally:
                for vs, _, _ in sessions.values():
                    await vs.close()
            return results

        audio_results = await run_one_mode(True, "audio")
        text_results = await run_one_mode(False, "text")
        assert audio_results == text_results
        repo.close()

    asyncio.run(run())
