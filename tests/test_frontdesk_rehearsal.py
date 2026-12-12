"""Full end-to-end call rehearsal suite covering Images 1-5 + Soft Kokoro TTS."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from fastapi.testclient import TestClient

from server.db import HospitalConfig, HospitalRepository
from server.voice.app import app, runtime
from server.voice.providers.kokoro_provider import KokoroTTSProvider, kokoro_models_available


def _swap_repo(tmp_path: Path, name: str):
    orig = (
        runtime.repo,
        runtime.tools.repo,
        runtime.agent.repo,
        runtime.payments._repo,
        runtime.escalation._repo,
        runtime.hold_worker._repo,
    )
    iso = HospitalRepository(HospitalConfig(db_path=str(tmp_path / name)))
    runtime.repo = iso
    runtime.tools.repo = iso
    runtime.agent.repo = iso
    runtime.payments._repo = iso
    runtime.escalation._repo = iso
    runtime.hold_worker._repo = iso
    runtime.agent.traces.clear()
    return iso, orig


def _restore_repo(iso: HospitalRepository, orig: tuple[Any, ...]) -> None:
    iso.close()
    (
        runtime.repo,
        runtime.tools.repo,
        runtime.agent.repo,
        runtime.payments._repo,
        runtime.escalation._repo,
        runtime.hold_worker._repo,
    ) = orig


def _recv_until(ws: Any, predicate: Callable[[dict[str, Any]], bool], max_msgs: int = 350) -> dict[str, Any]:
    for _ in range(max_msgs):
        msg = ws.receive()
        if msg.get("text"):
            data = json.loads(msg["text"])
            if predicate(data):
                return data
    raise AssertionError("Expected WebSocket event not received")


def _send_turn_and_wait_reply(ws: Any, text: str, lang: str = "en") -> tuple[str, list[dict[str, Any]]]:
    ws.send_text(json.dumps({"type": "text_turn", "text": text, "lang": lang, "t0_ms": 100.0}))
    events: list[dict[str, Any]] = []
    for _ in range(350):
        msg = ws.receive()
        if msg.get("text"):
            data = json.loads(msg["text"])
            events.append(data)
            if data.get("type") == "assistant_text" and not data.get("filler"):
                return str(data["text"]), events
    raise AssertionError(f"No assistant reply for turn: {text}")


def test_rehearsal_1_first_ring_sunday_rule_side_question_otp_hold_payment_booking(tmp_path: Path) -> None:
    iso, orig = _swap_repo(tmp_path, "rehearsal_book.sqlite3")
    try:
        with TestClient(app) as client:
            sid = "rehearse-book-1"
            with client.websocket_connect(f"/ws/call/{sid}") as ws:
                ready = _recv_until(ws, lambda m: m.get("type") == "session_ready")
                assert ready["session_id"] == sid
                greeting = _recv_until(ws, lambda m: m.get("type") == "assistant_text" and m.get("proactive"))
                assert "careplus hospital" in greeting["text"].lower()

                # Step 2: Sunday hospital-rule query -> checks Mon-Sat rule and offers Monday 11:00 AM
                r1, _ = _send_turn_and_wait_reply(ws, "Can I see Dr. Mehta this Sunday?")
                assert "monday to saturday" in r1.lower()
                assert "monday" in r1.lower()
                assert "11:00 am" in r1.lower()

                # Step 3: Mid-flow side question on service pricing -> exact INR 5500 + offers continue
                r2, _ = _send_turn_and_wait_reply(ws, "How much for MRI and X-ray?")
                assert "5500" in r2

                # Step 4: Provide identity to book offered Monday slot -> OOB OTP in SMS only
                r3, _ = _send_turn_and_wait_reply(ws, "Yes book that. My phone is 9876543210 and DOB is 1985-04-12.")
                assert "keypad" in r3.lower() or "verification" in r3.lower()
                sms_resp = client.get(f"/api/sessions/{sid}/notifications").json()
                otp_match = re.search(r"\b(\d{6})\b", sms_resp["oob_sms"][-1]["message"])
                assert otp_match, f"Expected 6-digit OTP in OOB SMS, got {sms_resp}"
                otp_code = otp_match.group(1)
                assert otp_code not in r3

                ws.send_text(json.dumps({"type": "keypad_otp", "code": otp_code}))
                verified = _recv_until(ws, lambda m: m.get("type") == "session_verified")
                assert verified["patient_name"] == "Rajesh Sharma"
                _recv_until(ws, lambda m: m.get("type") == "assistant_text" and m.get("proactive"))

                # Step 5: Ask for booking confirmation readback, then say yes
                r4, _ = _send_turn_and_wait_reply(ws, "Book Dr. Mehta Monday at 11 AM")
                assert "confirm" in r4.lower()
                r5, _ = _send_turn_and_wait_reply(ws, "Yes, please go ahead.")
                assert "payment link" in r5.lower() or "hold" in r5.lower()

                # Step 6: Claiming "I paid" orally cannot confirm without webhook
                r6, _ = _send_turn_and_wait_reply(ws, "I paid already")
                assert "cannot mark a booking paid from voice alone" in r6.lower()

                # Step 7: Complete sandbox checkout -> signed webhook commits appointment & speaks live confirmation
                sms_after = client.get(f"/api/sessions/{sid}/notifications").json()["oob_sms"]
                order_match = re.search(r"/checkout/(order_[a-zA-Z0-9]+)", sms_after[-1]["message"])
                assert order_match
                pay_resp = client.post(f"/checkout/{order_match.group(1)}/pay")
                assert pay_resp.status_code == 200
                confirmed_voice = _recv_until(ws, lambda m: m.get("type") == "assistant_text" and m.get("proactive"))
                assert "confirmed" in confirmed_voice["text"].lower()

                proof = client.get(f"/api/judge/proof/{sid}").json()
                assert proof["booking_ref"].startswith("apt_")
                assert proof["payments"][0]["status"] == "paid"
    finally:
        _restore_repo(iso, orig)


def test_rehearsal_2_department_handoffs_directory_and_frontdesk_console(tmp_path: Path) -> None:
    iso, orig = _swap_repo(tmp_path, "rehearsal_console.sqlite3")
    try:
        with TestClient(app) as client:
            sid = "rehearse-handoffs-1"
            with client.websocket_connect(f"/ws/call/{sid}") as ws:
                _recv_until(ws, lambda m: m.get("type") == "session_ready")
                _recv_until(ws, lambda m: m.get("type") == "assistant_text" and m.get("proactive"))

                # CarePlus directory checks
                r_lab, _ = _send_turn_and_wait_reply(ws, "Can I get a blood test at 7 in the evening?")
                assert "closed at 7:00 pm" in r_lab.lower() or "7:00 am to 6:00 pm" in r_lab.lower()
                r_nurses, _ = _send_turn_and_wait_reply(ws, "How many nurses are on the night shift?")
                assert "2 nurses" in r_nurses.lower()

                # 5 Frontdesk department-routed handoffs
                r_bill, _ = _send_turn_and_wait_reply(ws, "I need help with MRI pre-approval, policy number 4491, callback before 5 PM.")
                assert "billing desk" in r_bill.lower()

                r_diag, _ = _send_turn_and_wait_reply(ws, "My blood test report not received yet, ordered by Dr. Mehta.")
                assert "diagnostics" in r_diag.lower()

                r_opd, _ = _send_turn_and_wait_reply(ws, "I want a second opinion in orthopedics, change of doctor.")
                assert "opd front desk" in r_opd.lower()

                r_oncall, _ = _send_turn_and_wait_reply(ws, "I have a post-discharge question at 2:10 AM.")
                assert "on-call team" in r_oncall.lower()

                r_triage, _ = _send_turn_and_wait_reply(ws, "One more thing. I've had some chest tightness since yesterday.")
                assert "108" in r_triage or "emergency" in r_triage.lower() or "triage" in r_triage.lower()

            console = client.get("/api/frontdesk/console").json()
            dq = console["department_queues"]
            assert dq["billing_desk"] >= 1
            assert dq["diagnostics"] >= 1
            assert dq["opd_front_desk"] >= 1
            assert dq["on_call_team"] >= 1
            assert dq["triage_nurse_line"] >= 1

            billing_hoff = next(h for h in console["handoffs"] if h["department_queue"] == "billing_desk")
            upd = client.post(
                f"/api/frontdesk/handoffs/{billing_hoff['handoff_id']}/status",
                json={"board_status": "resolved", "staff_id": "billing_anita", "note": "Pre-approval submitted"},
            )
            assert upd.status_code == 200
            assert upd.json()["handoff"]["board_status"] == "resolved"
    finally:
        _restore_repo(iso, orig)


def test_rehearsal_3_soft_kokoro_voice_renders_audible_wav() -> None:
    if not kokoro_models_available():
        return
    tts = KokoroTTSProvider(voice="soft_warm", speed=0.90, softness_peak=0.66)
    wav = tts.render_wav_sync("Good morning, CarePlus Hospital. How may I help you today?", lang="en")
    assert wav[:4] == b"RIFF"
    assert len(wav) > 8000

    with TestClient(app) as client:
        resp = client.post(
            "/api/voice/preview",
            json={"text": "Welcome to CarePlus Hospital.", "voice": "soft_warm", "speed": 0.90, "lang": "en"},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("audio/wav")
        assert resp.content[:4] == b"RIFF"


def test_rehearsal_4_manual_desk_actions_greeting_and_post_offer_confirm(tmp_path: Path) -> None:
    iso, orig = _swap_repo(tmp_path, "reh4.sqlite3")
    try:
        with TestClient(app) as client:
            # 1. Greeting, post-offer "Yes", and non-medical fragment not hitting fasting blood glucose KB
            with client.websocket_connect("/ws/call/reh4-flow") as ws:
                _recv_until(ws, lambda m: m.get("type") == "assistant_text")
                r_hi, _ = _send_turn_and_wait_reply(ws, "Hello.")
                assert "doctor" in r_hi.lower() or "careplus" in r_hi.lower() or "help" in r_hi.lower()

                r_sun, _ = _send_turn_and_wait_reply(ws, "Can I see Dr. Mehta this Sunday?")
                assert "monday" in r_sun.lower()

                r_yes, _ = _send_turn_and_wait_reply(ws, "Yes, please.")
                assert "did not catch" not in r_yes.lower()
                assert "phone" in r_yes.lower() or "verify" in r_yes.lower() or "book" in r_yes.lower()

                r_frag, _ = _send_turn_and_wait_reply(ws, "do all those functions. And,")
                assert "fasting blood glucose" not in r_frag.lower()

            # 2. Manual Front Desk actions on console + hourly_volume
            console0 = client.get("/api/frontdesk/console").json()
            assert "hourly_volume" in console0 and len(console0["hourly_volume"]) == 12
            avail_slot = next(s for s in console0["records"]["slots"] if s["status"] == "available")
            bed = console0["records"]["beds"][0]
            doc = console0["records"]["doctors"][0]

            r_book = client.post(
                "/api/frontdesk/manual-action",
                json={
                    "action": "book_appointment",
                    "payload": {
                        "slot_id": avail_slot["slot_id"],
                        "patient_name": "Kiran Walkin",
                        "phone": "9811122334",
                        "dob": "1991-04-12",
                    },
                },
            )
            assert r_book.status_code == 200
            appt_id = r_book.json()["result"]["appointment_id"]

            r_bed = client.post(
                "/api/frontdesk/manual-action",
                json={"action": "set_bed_status", "payload": {"bed_id": bed["bed_id"], "status": "occupied"}},
            )
            assert r_bed.status_code == 200 and r_bed.json()["result"]["status"] == "occupied"

            r_fee = client.post(
                "/api/frontdesk/manual-action",
                json={"action": "update_doctor_fee", "payload": {"doctor_id": doc["doctor_id"], "fee_inr": 950}},
            )
            assert r_fee.status_code == 200 and r_fee.json()["result"]["fee_inr"] == 950

            r_nurse = client.post(
                "/api/frontdesk/manual-action",
                json={"action": "add_nurse", "payload": {"name": "Nurse Kavya", "department": "Cardiology OPD"}},
            )
            assert r_nurse.status_code == 200 and r_nurse.json()["result"]["name"] == "Nurse Kavya"

            r_cancel = client.post(
                "/api/frontdesk/manual-action",
                json={"action": "cancel_appointment", "payload": {"appointment_id": appt_id}},
            )
            assert r_cancel.status_code == 200 and r_cancel.json()["result"]["status"] == "cancelled"
    finally:
        _restore_repo(iso, orig)
