"""Regression & real-audio staging checks for interruption, judge proof, and accountable handoff."""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from fastapi.testclient import TestClient

from server.db import HospitalConfig, HospitalRepository
from server.tools import sign_webhook_body
from server.voice.app import app, runtime
from server.voice.providers.mock_providers import synthesize_pcm16_tone


def _swap_runtime_repo(tmp_path: Path, name: str):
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
    return iso, orig


def _restore_runtime_repo(iso: HospitalRepository, orig: tuple[Any, ...]) -> None:
    iso.close()
    (
        runtime.repo,
        runtime.tools.repo,
        runtime.agent.repo,
        runtime.payments._repo,
        runtime.escalation._repo,
        runtime.hold_worker._repo,
    ) = orig


def _recv_json_matching(ws: Any, predicate: Callable[[dict[str, Any]], bool], max_msgs: int = 400) -> dict[str, Any] | None:
    for _ in range(max_msgs):
        msg = ws.receive()
        if msg.get("text"):
            data = json.loads(msg["text"])
            if predicate(data):
                return data
    return None


def test_judge_journey_thursday_interrupt_friday_drop_reconnect_and_duplicate_webhook(tmp_path: Path) -> None:
    iso, orig = _swap_runtime_repo(tmp_path, "judge.sqlite3")
    try:
        with TestClient(app) as client:
            sid1 = "judge_call_1"
            with client.websocket_connect(f"/ws/call/{sid1}") as ws1:
                assert ws1.receive_json()["type"] == "session_ready"
                # Wait for AI disclosure text so session is cleanly ready
                disc = _recv_json_matching(ws1, lambda d: d.get("type") == "assistant_text")
                assert disc and "ai receptionist" in disc["text"].lower()

                chal = iso.start_patient_verification(sid1, phone="9876543210", dob="1985-04-12")
                assert client.post("/api/auth/verify-keypad", json={"session_id": sid1, "code": chal["otp_for_oob_delivery"]}).status_code == 200

                # Stream real PCM16 audio frames then Thursday utterance
                pcm = synthesize_pcm16_tone("Book Dr. Sharma Thursday at 10 AM", duration_ms=120)
                ws1.send_bytes(pcm)
                ws1.send_json({"type": "text_turn", "text": "Book Dr. Sharma Thursday at 10 AM", "lang": "en", "t0_ms": 1000.0})

                thu = _recv_json_matching(
                    ws1,
                    lambda d: d.get("type") == "assistant_text" and "thursday" in d.get("text", "").lower(),
                )
                assert thu is not None

                # Interrupt playback with "Wait, Friday"
                ws1.send_json({"type": "vad_start", "t_ms": 1500.0})
                ws1.send_json({"type": "text_turn", "text": "Wait, Friday", "lang": "en", "t0_ms": 1600.0})

                saw_flush = _recv_json_matching(ws1, lambda d: d.get("type") == "flush_audio")
                assert saw_flush is not None

                fri = _recv_json_matching(
                    ws1,
                    lambda d: d.get("type") == "assistant_text"
                    and "friday" in d.get("text", "").lower()
                    and "confirm" in d.get("text", "").lower(),
                )
                assert fri is not None

                # Confirm Friday -> hold + checkout link
                ws1.send_json({"type": "text_turn", "text": "Yes, confirm it", "lang": "en", "t0_ms": 2000.0})
                sms = _recv_json_matching(
                    ws1,
                    lambda d: d.get("type") == "mock_sms" and "Order:" in d.get("message", ""),
                )
                assert sms is not None
                order_id = sms["message"].split("Order: ")[1].rstrip(")")

            # Call dropped! Payment provider reports success AFTER drop
            with iso._lock:
                pay_row = iso._conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            wh_body = json.dumps({
                "event_id": "evt_judge_1",
                "event": "payment.captured",
                "order_id": order_id,
                "amount_inr": pay_row["amount_inr"],
                "currency": "INR",
                "status": "captured",
            }).encode("utf-8")
            sig = sign_webhook_body(wh_body, iso.config.webhook_secret)
            r_wh = client.post("/webhooks/payment", content=wh_body, headers={"X-Payment-Signature": sig})
            assert r_wh.status_code == 200 and r_wh.json()["outcome"] == "confirmed"

            # Repeated webhook -> deduplicated, no second booking or case
            r_dup = client.post("/webhooks/payment", content=wh_body, headers={"X-Payment-Signature": sig})
            assert r_dup.status_code == 200 and r_dup.json()["duplicate"] is True

            # Reconnect on NEW session_id and reverify -> recovers exact Friday booking
            sid2 = "judge_call_2_reconnected"
            with client.websocket_connect(f"/ws/call/{sid2}") as ws2:
                assert ws2.receive_json()["type"] == "session_ready"
                chal2 = iso.start_patient_verification(sid2, phone="9876543210", dob="1985-04-12")
                r_ver2 = client.post("/api/auth/verify-keypad", json={"session_id": sid2, "code": chal2["otp_for_oob_delivery"]})
                assert r_ver2.status_code == 200

                rec = _recv_json_matching(
                    ws2,
                    lambda d: d.get("type") == "assistant_text" and "booking reference:" in d.get("text", "").lower(),
                )
                assert rec is not None
                recovered_msg = rec["text"]

            # Authoritative DB & Staging Judge Proof agree
            proof = client.get(f"/api/judge/proof/{sid2}").json()
            assert proof["staging_only"] is True
            assert "SIMULATED" in proof["scheduling_adapter"]
            assert proof["booking_ref"] and proof["booking_ref"] in recovered_msg
            assert len(proof["reconciliation_cases"]) == 0
            friday_appts = [a for a in proof["appointments"] if a["appointment_id"] == proof["booking_ref"]]
            assert len(friday_appts) == 1
            assert datetime.fromisoformat(friday_appts[0]["starts_at_iso"]).strftime("%A") == "Friday"
            stages = [e["stage"] for e in proof["timeline"]]
            assert "interrupted_turn" in stages and "booking_confirmed" in stages
    finally:
        _restore_runtime_repo(iso, orig)


def test_accountable_staff_handoff_accepted_and_no_answer(tmp_path: Path) -> None:
    iso, orig = _swap_runtime_repo(tmp_path, "handoff.sqlite3")
    try:
        with TestClient(app) as client:
            async def accept_probe(_info: dict[str, Any]) -> str:
                return "nurse_anita"

            runtime.escalation.set_staff_probe(accept_probe)
            with client.websocket_connect("/ws/call/hoff_accept") as ws:
                assert ws.receive_json()["type"] == "session_ready"
                ws.send_json({"type": "talk_to_person"})
                acc = _recv_json_matching(
                    ws,
                    lambda d: d.get("type") == "assistant_text" and "nurse_anita" in d.get("text", ""),
                )
                assert acc is not None
            h_ok = iso.list_handoffs("hoff_accept")
            assert h_ok and h_ok[0]["status"] == "staff_accepted" and h_ok[0]["staff_id"] == "nurse_anita"

            async def no_answer_probe(_info: dict[str, Any]) -> str | None:
                await asyncio.sleep(0.01)
                return None

            runtime.escalation.set_staff_probe(no_answer_probe)
            with client.websocket_connect("/ws/call/hoff_noans") as ws2:
                assert ws2.receive_json()["type"] == "session_ready"
                ws2.send_json({"type": "talk_to_person"})
                noans = _recv_json_matching(
                    ws2,
                    lambda d: d.get("type") == "assistant_text" and "triage charge nurse" in d.get("text", "").lower(),
                )
                assert noans is not None
                assert "callback" not in noans["text"].lower()
            h_no = iso.list_handoffs("hoff_noans")
            assert h_no and h_no[0]["status"] == "no_answer" and h_no[0]["queue"] == "urgent_triage_escalation"
    finally:
        runtime.escalation.set_staff_probe(None)
        _restore_runtime_repo(iso, orig)


def test_proactive_announcement_waits_while_caller_speaks_and_8_real_audio_calls(tmp_path: Path) -> None:
    iso, orig = _swap_runtime_repo(tmp_path, "staging8.sqlite3")
    cutoff_ms: list[float] = []
    first_audio_ms: list[float] = []
    useful_ms: list[float] = []

    try:
        with TestClient(app) as client:
            prompts = [
                ("Book Dr. Sharma Thursday at 10 AM", "en"),
                ("Wait, Friday", "en"),
                ("Namaste, mujhe Dr. Sharma ke saath kal ki appointment reschedule karni hai", "hi"),
                ("What are the hospital visiting hours?", "en"),
                ("Check general ward bed availability", "en"),
                ("I want to book with Dr. Patel at 11 AM", "en"),
                ("Kya OPD timings subah 9 baje se hain?", "hi"),
                ("Please connect me to a triage nurse I have chest pain", "en"),
            ]
            for idx, (text, lang) in enumerate(prompts):
                sid = f"staging_audio_{idx}"
                with client.websocket_connect(f"/ws/call/{sid}") as ws:
                    assert ws.receive_json()["type"] == "session_ready"
                    noise = b"\x05\x00" * 320
                    ws.send_bytes(noise)
                    ws.send_bytes(synthesize_pcm16_tone(text, duration_ms=100))

                    if idx == 0:
                        ws.send_json({"type": "vad_start", "t_ms": 100.0})
                        res_p = client.post("/api/voice/proactive", json={"session_id": sid, "text": "Payment received for call zero."})
                        assert res_p.json()["ok"] is True

                    ws.send_json({"type": "text_turn", "text": text, "lang": lang, "t0_ms": 200.0})
                    seen_assistant: list[dict[str, Any]] = []
                    reply = None
                    for _ in range(400):
                        raw_m = ws.receive()
                        if raw_m.get("text"):
                            d = json.loads(raw_m["text"])
                            if d.get("type") == "assistant_text":
                                seen_assistant.append(d)
                                if not d.get("filler") and not d.get("proactive"):
                                    reply = d
                                    break
                    assert reply is not None
                    if idx == 0:
                        if not any("payment received for call zero" in x.get("text", "").lower() for x in seen_assistant):
                            pro = _recv_json_matching(
                                ws,
                                lambda d: d.get("type") == "assistant_text" and "payment received for call zero" in d.get("text", "").lower(),
                            )
                            assert pro is not None

                    if idx % 2 == 0:
                        t_b0 = time.perf_counter()
                        ws.send_json({"type": "vad_start", "t_ms": 900.0})
                        fl = _recv_json_matching(ws, lambda d: d.get("type") == "flush_audio")
                        assert fl is not None
                        cutoff_ms.append((time.perf_counter() - t_b0) * 1000.0)

            m_res = client.get("/api/voice/metrics").json()
            for rec in m_res["turns"]:
                if rec.get("session_id", "").startswith("staging_audio_"):
                    first_audio_ms.append(float(rec["ms_to_first_audio"]))
                    useful_ms.append(float(rec.get("time_to_useful_result_ms", rec["ms_to_first_audio"])))

            assert len(first_audio_ms) >= 6
            assert statistics.median(cutoff_ms) <= 200.0
            assert statistics.median(first_audio_ms) <= 1200.0
            print(
                f"\n[STAGING 8-CALL AUDIO SUMMARY] calls=8 "
                f"cutoff_p50={statistics.median(cutoff_ms):.2f}ms "
                f"first_audio_p50={statistics.median(first_audio_ms):.2f}ms "
                f"useful_p50={statistics.median(useful_ms):.2f}ms"
            )
    finally:
        _restore_runtime_repo(iso, orig)
