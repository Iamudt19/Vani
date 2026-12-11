"""Repeatable end-to-end verification suite covering all Section 5 scenarios."""

from __future__ import annotations

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from server.agent import ReceptionistAgent
from server.db import (
    AccessDeniedError,
    HospitalConfig,
    HospitalRepository,
    PolicyViolationError,
    ResourceUnavailableError,
)
from server.knowledge import ApprovedKnowledgeRetriever
from server.safety import DeterministicSafetyChecker
from server.tools import (
    HoldExpiryWorker,
    PaymentWebhookService,
    ScopedToolRegistry,
    StaffEscalationService,
    sign_webhook_body,
)
from server.voice.app import LiveEventBus, app, runtime
from server.voice.audio_cache import AudioCache
from server.voice.config import VoiceConfig
from server.voice.metrics import TurnMetricsCollector
from server.voice.pipeline import VoiceSession
from server.voice.providers.mock_providers import MockSTTProvider, MockTTSProvider


class _VoiceRecorder:
    def __init__(self, active_sessions: set[str]) -> None:
        self.active = active_sessions
        self.spoken: list[tuple[str, str]] = []

    async def say_proactive(self, session_id: str, text: str) -> bool:
        if session_id not in self.active:
            return False
        self.spoken.append((session_id, text))
        return True


def _build_stack(tmp_path: Path, *, payment_mode: str = "deposit"):
    cfg = HospitalConfig(
        db_path=str(tmp_path / "test_vani.sqlite3"),
        payment_mode=payment_mode,  # type: ignore[arg-type]
        deposit_amount_inr=500,
        hold_ttl_seconds=600,
        bed_stale_threshold_seconds=300,
    )
    repo = HospitalRepository(cfg)
    bus = LiveEventBus()
    safety = DeterministicSafetyChecker()
    kb = ApprovedKnowledgeRetriever()
    active_calls: set[str] = set()
    voice = _VoiceRecorder(active_calls)
    oob_messages: list[tuple[str, str, str]] = []

    async def oob_sender(sid: str, sender: str, msg: str) -> None:
        oob_messages.append((sid, sender, msg))

    esc = StaffEscalationService(repo, bus, connect_timeout_sec=0.05)
    tools = ScopedToolRegistry(repo=repo, knowledge=kb, event_bus=bus, escalation=esc, oob_sender=oob_sender)
    agent = ReceptionistAgent(repo=repo, safety=safety, tools=tools, event_bus=bus)
    payments = PaymentWebhookService(repo, bus, voice, oob_sms_sender=oob_sender)
    return cfg, repo, bus, esc, tools, agent, payments, voice, active_calls, oob_messages


async def _say(agent: ReceptionistAgent, session_id: str, text: str, lang: str = "en") -> str:
    chunks = []
    async for ch in agent.handle_turn(session_id, text, lang):
        if ch.kind in {"speech", "final"}:
            chunks.append(ch.text)
    return " ".join(chunks)


def test_e2e_appointment_otp_oob_i_paid_and_signed_webhook(tmp_path: Path) -> None:
    async def run() -> None:
        cfg, repo, bus, _esc, _tools, agent, payments, voice, active, oob = _build_stack(tmp_path)
        sid = "call_e2e_book"
        active.add(sid)
        repo.get_or_create_session(sid)
        repo.update_session(sid, active=True)

        # 1. Public availability query
        r1 = await _say(agent, sid, "Hi, I want to book an appointment with Dr. Sharma at 10 AM")
        assert "mobile number" in r1.lower()

        # 2. Provide phone -> DOB -> name (new patient) -> OOB verification
        r2 = await _say(agent, sid, "My phone is 9899001122")
        assert "date of birth" in r2.lower()
        r3 = await _say(agent, sid, "1995-05-10")
        assert "full name" in r3.lower()
        r4 = await _say(agent, sid, "My name is Ananya Roy")
        assert "do not say it aloud" in r4.lower()

        # Verify OTP was delivered ONLY OOB and NEVER appears in transcripts or agent reply
        assert any("VANI-AUTH" == s for _, s, _ in oob)
        otp_msg = next(m for _, s, m in oob if s == "VANI-AUTH")
        otp_code = otp_msg.split("code: ")[1][:6]
        assert otp_code not in r4
        assert all(otp_code not in str(e.to_dict()) for e in bus.history)

        # Speaking OTP aloud must be refused
        r_otp_aloud = await _say(agent, sid, f"My OTP is {otp_code}")
        assert "don't say your verification code" in r_otp_aloud.lower()

        # 3. Verify out-of-band via keypad
        ver = repo.verify_keypad_otp(sid, otp_code)
        assert ver["verified"] is True

        # 4. Read-back confirmation -> explicit YES -> hold + hosted payment link
        r5 = await _say(agent, sid, "Proceed with 10 AM Dr. Sharma")
        assert "confirm" in r5.lower() and "800" in r5
        r6 = await _say(agent, sid, "Yes, confirm it")
        assert "payment link" in r6.lower()

        pay_sms = next(m for _, s, m in oob if s == "VANI-PAY")
        order_id = pay_sms.split("Order: ")[1].rstrip(")")

        # 5. Caller says "I paid" without webhook -> MUST NOT confirm!
        r_ipaid = await _say(agent, sid, "I paid already!")
        assert "cannot mark a booking paid from voice alone" in r_ipaid.lower()
        appts_before = repo.get_patient_appointments(sid)
        assert len(appts_before) == 0

        # 6. Invalid webhook signature -> 401
        raw_bad = json.dumps({"event_id": "evt_1", "order_id": order_id, "amount_inr": 500, "currency": "INR", "status": "captured"}).encode()
        code_bad, _ = await payments.handle_raw_webhook(raw_body=raw_bad, signature="bad_sig")
        assert code_bad == 401

        # 7. Valid signed webhook -> commits booking & speaks mid-call!
        raw_ok = json.dumps({"event_id": "evt_ok_1", "order_id": order_id, "amount_inr": 500, "currency": "INR", "status": "captured"}).encode()
        sig_ok = sign_webhook_body(raw_ok, cfg.webhook_secret)
        code_ok, res_ok = await payments.handle_raw_webhook(raw_body=raw_ok, signature=sig_ok)
        assert code_ok == 200 and res_ok["outcome"] == "confirmed"
        assert len(voice.spoken) == 1 and "confirmed" in voice.spoken[0][1].lower()

        # 8. Duplicate webhook -> idempotent, NO second spoken confirmation
        code_dup, res_dup = await payments.handle_raw_webhook(raw_body=raw_ok, signature=sig_ok)
        assert code_dup == 200 and res_dup["duplicate"] is True
        assert len(voice.spoken) == 1

        # 9. Out-of-order late failure webhook after already paid -> never downgrades!
        raw_ooo = json.dumps({"event_id": "evt_late_fail", "order_id": order_id, "amount_inr": 500, "currency": "INR", "status": "failed"}).encode()
        code_ooo, res_ooo = await payments.handle_raw_webhook(raw_body=raw_ooo, signature=sign_webhook_body(raw_ooo, cfg.webhook_secret))
        assert code_ooo == 200 and res_ooo["outcome"] == "already_paid_out_of_order"
        appts_after = repo.get_patient_appointments(sid)
        assert len(appts_after) == 1 and appts_after[0]["status"] == "confirmed"
        repo.close()

    asyncio.run(run())


def test_e2e_late_webhook_after_hold_expiry_creates_reconciliation_and_refund(tmp_path: Path) -> None:
    async def run() -> None:
        cfg, repo, bus, _esc, _tools, _agent, payments, voice, active, _oob = _build_stack(tmp_path)
        sid = "call_late_wh"
        active.add(sid)
        repo.get_or_create_session(sid)
        repo.update_session(sid, active=True)
        chal = repo.start_patient_verification(sid, phone="9876543210", dob="1985-04-12")
        repo.verify_keypad_otp(sid, chal["otp_for_oob_delivery"])

        hold = repo.claim_slot_hold(sid, "slot_patel_11am")
        order = repo.create_payment_order(sid, hold["hold_id"])

        # Force hold expiration before webhook arrives
        past = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
        with repo._tx() as conn:
            conn.execute("UPDATE holds SET expires_at = ? WHERE hold_id = ?", (past, hold["hold_id"]))
        worker = HoldExpiryWorker(repo, bus)
        expired_count = await worker.run_once()
        assert expired_count == 1

        # Late webhook arrives -> reconciliation case + refund + honest spoken message
        raw = json.dumps({"event_id": "evt_late_1", "order_id": order["order_id"], "amount_inr": 500, "currency": "INR", "status": "captured"}).encode()
        code, res = await payments.handle_raw_webhook(raw_body=raw, signature=sign_webhook_body(raw, cfg.webhook_secret))
        assert code == 200 and res["outcome"] == "reconcile_and_refunded"
        cases = repo.list_reconciliation_cases(sid)
        assert len(cases) == 1 and cases[0]["refund_status"] == "refunded_sandbox"
        assert any("payment received, booking not confirmed" in msg.lower() for _, msg in voice.spoken)
        repo.close()

    asyncio.run(run())


def test_e2e_concurrent_slot_race_only_one_winner(tmp_path: Path) -> None:
    cfg = HospitalConfig(db_path=str(tmp_path / "race.sqlite3"))
    repo = HospitalRepository(cfg)
    for sid, phone, dob in [("race_1", "9876543210", "1985-04-12"), ("race_2", "9811112222", "1990-08-21")]:
        repo.get_or_create_session(sid)
        ch = repo.start_patient_verification(sid, phone=phone, dob=dob)
        repo.verify_keypad_otp(sid, ch["otp_for_oob_delivery"])

    def try_claim(sid: str) -> str:
        try:
            hold = repo.claim_slot_hold(sid, "slot_sharma_4pm")
            return f"ok:{hold['hold_id']}"
        except ResourceUnavailableError:
            return "taken"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(try_claim, ["race_1", "race_2"]))

    assert sum(1 for o in outcomes if o.startswith("ok:")) == 1
    assert outcomes.count("taken") == 1
    repo.close()


def test_e2e_cross_patient_cross_hospital_and_failed_reschedule_preserves_old(tmp_path: Path) -> None:
    cfg = HospitalConfig(db_path=str(tmp_path / "iso.sqlite3"))
    repo = HospitalRepository(cfg)

    # Authenticate Rajesh in hosp_main
    repo.get_or_create_session("s_rajesh", hospital_id="hosp_main")
    ch = repo.start_patient_verification("s_rajesh", phone="9876543210", dob="1985-04-12")
    repo.verify_keypad_otp("s_rajesh", ch["otp_for_oob_delivery"])

    # Cross-patient / cross-hospital appointment reschedule denied
    try:
        repo.reschedule_appointment("s_rajesh", "apt_meera_north", "slot_sharma_10am")
        assert False, "Expected AccessDeniedError"
    except AccessDeniedError:
        pass

    # Cross-hospital slot claim denied
    try:
        repo.claim_slot_hold("s_rajesh", "slot_rao_north_2pm")
        assert False, "Expected AccessDeniedError"
    except AccessDeniedError:
        pass

    # Staff override denied across hospitals
    repo.get_or_create_session("s_priya", hospital_id="hosp_main")
    ch2 = repo.start_patient_verification("s_priya", phone="9811112222", dob="1990-08-21")
    repo.verify_keypad_otp("s_priya", ch2["otp_for_oob_delivery"])
    bed_hold = repo.claim_bed_hold("s_priya", "bed_semi_201")

    repo.get_or_create_session("s_staff_north", hospital_id="hosp_north")
    repo.assign_staff_identity("s_staff_north", staff_id="st_n1", staff_role="bed_coordinator", hospital_id="hosp_north")
    try:
        repo.staff_override_bed("s_staff_north", bed_hold["hold_id"], "wrong hospital")
        assert False, "Expected AccessDeniedError"
    except AccessDeniedError:
        pass

    # Failed reschedule (target slot already booked) preserves Rajesh's old appointment!
    try:
        repo.reschedule_appointment("s_rajesh", "apt_rajesh_1", "slot_sharma_booked_rajesh")
        assert False, "Expected ResourceUnavailableError"
    except ResourceUnavailableError:
        pass
    appts = repo.get_patient_appointments("s_rajesh")
    assert len(appts) == 1 and appts[0]["slot_id"] == "slot_sharma_booked_rajesh" and appts[0]["status"] == "confirmed"
    repo.close()


def test_e2e_bed_guardrails_stale_bed_and_hinglish_interruption(tmp_path: Path) -> None:
    async def run() -> None:
        _cfg, repo, bus, _esc, _tools, agent, _pay, _voice, _act, _oob = _build_stack(tmp_path)

        # 1. Patient without admission order cannot hold a bed
        repo.get_or_create_session("s_amit")
        ch = repo.start_patient_verification("s_amit", phone="9833334444", dob="1988-01-15")
        repo.verify_keypad_otp("s_amit", ch["otp_for_oob_delivery"])
        try:
            repo.claim_bed_hold("s_amit", "bed_gen_101")
            assert False, "Expected PolicyViolationError for missing admission order"
        except PolicyViolationError:
            pass

        # 2. ICU bed cannot be AI-booked
        repo.get_or_create_session("s_priya")
        ch2 = repo.start_patient_verification("s_priya", phone="9811112222", dob="1990-08-21")
        repo.verify_keypad_otp("s_priya", ch2["otp_for_oob_delivery"])
        try:
            repo.claim_bed_hold("s_priya", "bed_icu_401")
            assert False, "Expected PolicyViolationError for ICU"
        except PolicyViolationError:
            pass

        # 3. Stale bed data triggers stale warning and blocks automatic bed hold
        stale_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        with repo._tx() as conn:
            conn.execute("UPDATE beds SET updated_at = ? WHERE bed_id = 'bed_semi_201'", (stale_ts,))
        bed_reply = await _say(agent, "s_priya", "Check bed availability")
        assert "not updated recently" in bed_reply.lower()
        try:
            repo.claim_bed_hold("s_priya", "bed_semi_201")
            assert False, "Expected PolicyViolationError for stale bed feed"
        except PolicyViolationError:
            pass

        # 4. Hinglish conversation + interruption in Pipecat VoiceSession
        cache = AudioCache(sample_rate=16000)
        await cache.warm()
        metrics = TurnMetricsCollector(bus)
        controls = []
        session = VoiceSession(
            session_id="s_rajesh_hi",
            config=VoiceConfig(mode="optimized"),
            stt=MockSTTProvider(chunk_delay_ms=10.0),
            tts=MockTTSProvider(ttfb_ms=80.0),
            safety=DeterministicSafetyChecker(),
            agent=agent,
            escalator=StaffEscalationService(repo, bus),
            event_bus=bus,
            metrics=metrics,
            audio_cache=cache,
            on_audio=lambda _b, _t, _f: asyncio.sleep(0),
            on_control=lambda c: asyncio.sleep(0, result=controls.append(c)),
        )
        await session.start()
        try:
            repo.get_or_create_session("s_rajesh_hi")
            ch_r = repo.start_patient_verification("s_rajesh_hi", phone="9876543210", dob="1985-04-12")
            repo.verify_keypad_otp("s_rajesh_hi", ch_r["otp_for_oob_delivery"])

            await session.inject_text_turn("Namaste, mujhe Dr. Sharma ke saath kal ki appointment reschedule karni hai", lang="hi")
            await asyncio.sleep(0.12)
            stop_ms = await session.trigger_barge_in(reason="caller_interrupt")
            assert stop_ms < 100.0
            assert any(c.get("type") == "flush_audio" for c in controls)
        finally:
            await session.close()
        repo.close()

    asyncio.run(run())


def test_e2e_outage_dropped_call_recap_and_unanswered_staff_transfer(tmp_path: Path) -> None:
    async def run() -> None:
        _cfg, repo, _bus, _esc, _tools, agent, _pay, _voice, _act, _oob = _build_stack(tmp_path)

        # 1. Provider outage -> honest response without guessing
        repo.get_or_create_session("s_outage")
        repo.set_outage("db", True)
        r_out = await _say(agent, "s_outage", "Check Dr. Sharma slots")
        assert "unavailable" in r_out.lower()
        repo.set_outage("db", False)

        # 2. Dropped call -> re-verify -> recap ONLY committed state (not unconfirmed holds)
        repo.get_or_create_session("s_drop")
        ch = repo.start_patient_verification("s_drop", phone="9876543210", dob="1985-04-12")
        repo.verify_keypad_otp("s_drop", ch["otp_for_oob_delivery"])
        # Claim an unpaid hold (uncommitted) alongside Rajesh's existing confirmed appointment
        repo.claim_slot_hold("s_drop", "slot_patel_11am")
        repo.mark_call_disconnected("s_drop")

        # After disconnect, session must require fresh verification!
        r_unver = await _say(agent, "s_drop", "What is booked on my account?")
        assert "mobile number" in r_unver.lower()
        ch2 = repo.start_patient_verification("s_drop", phone="9876543210", dob="1985-04-12")
        repo.verify_keypad_otp("s_drop", ch2["otp_for_oob_delivery"])
        r_recap = await _say(agent, "s_drop", "What is booked on my account?")
        assert "dr. sharma" in r_recap.lower()
        assert "patel" not in r_recap.lower()  # unpaid hold NOT reported as booked!

        # 3. Unanswered staff transfer -> honest message & queued handoff
        r_handoff = await _say(agent, "s_drop", "Talk to a person please")
        assert "no staff member picked up" in r_handoff.lower()
        repo.close()

    asyncio.run(run())


def test_e2e_checkout_and_dashboard_ws_agree_with_authoritative_db(tmp_path: Path) -> None:
    orig_repo = runtime.repo
    orig_tools_repo = runtime.tools.repo
    orig_agent_repo = runtime.agent.repo
    orig_pay_repo = runtime.payments._repo
    orig_esc_repo = runtime.escalation._repo
    orig_hw_repo = runtime.hold_worker._repo

    iso_repo = HospitalRepository(HospitalConfig(db_path=str(tmp_path / "ws_e2e.sqlite3")))
    runtime.repo = iso_repo
    runtime.tools.repo = iso_repo
    runtime.agent.repo = iso_repo
    runtime.payments._repo = iso_repo
    runtime.escalation._repo = iso_repo
    runtime.hold_worker._repo = iso_repo

    try:
        with TestClient(app) as client:
            with client.websocket_connect("/ws/dashboard") as dash_ws:
                with client.websocket_connect("/ws/call/ws_e2e_1") as call_ws:
                    ready = call_ws.receive_json()
                    assert ready["type"] == "session_ready"

                    # Authenticate Rajesh via repository + keypad endpoint
                    chal = runtime.repo.start_patient_verification("ws_e2e_1", phone="9876543210", dob="1985-04-12")
                    res_ver = client.post(
                        "/api/auth/verify-keypad",
                        json={"session_id": "ws_e2e_1", "code": chal["otp_for_oob_delivery"]},
                    )
                    assert res_ver.status_code == 200 and res_ver.json()["ok"] is True

                    # Create hold & payment order then pay via hosted sandbox checkout endpoint
                    hold = runtime.repo.claim_slot_hold("ws_e2e_1", "slot_verma_1030am")
                    order = runtime.repo.create_payment_order("ws_e2e_1", hold["hold_id"])
                    pay_res = client.post(f"/checkout/{order['order_id']}/pay")
                    assert pay_res.status_code == 200 and pay_res.json()["outcome"] == "confirmed"

                    # Verify authoritative DB agrees
                    appts = runtime.repo.get_patient_appointments("ws_e2e_1")
                    assert any(a["slot_id"] == "slot_verma_1030am" and a["status"] == "confirmed" for a in appts)

                    # Verify dashboard WS received payment_event + hold_update
                    seen_types = set()
                    for _ in range(250):
                        evt = dash_ws.receive_json()
                        if evt.get("session_id") == "ws_e2e_1":
                            seen_types.add(evt.get("type"))
                        if {"payment_event", "hold_update"}.issubset(seen_types):
                            break
                    assert {"payment_event", "hold_update"}.issubset(seen_types)
    finally:
        iso_repo.close()
        runtime.repo = orig_repo
        runtime.tools.repo = orig_tools_repo
        runtime.agent.repo = orig_agent_repo
        runtime.payments._repo = orig_pay_repo
        runtime.escalation._repo = orig_esc_repo
        runtime.hold_worker._repo = orig_hw_repo
