from __future__ import annotations

import json
import time
import unittest

from fastapi.testclient import TestClient

from server.agent.orchestrator import HospitalAgent
from server.agent.state_machine import InvalidStateTransition
from server.agent.stubs.events_stub import MockEventBus
from server.agent.stubs.knowledge_stub import MockKnowledgeService
from server.agent.stubs.safety_stub import MockSafetyService
from server.agent.stubs.voice_stub import MockVoiceService
from server.agent.unified_app import create_unified_app
from server.db.config import BackendSettings, HospitalConfig
from server.db.repository import DatabaseRepository
from server.tools.guardrails import ToolPermissionError
from server.tools.hold_worker import HoldExpiryWorker
from server.tools.payments import compute_razorpay_signature, confirm_payment_transaction


async def _collect_turn(agent: HospitalAgent, session_id: str, text: str, lang: str = "en"):
    chunks = []
    async for ch in agent.handle_turn(session_id, text, lang):
        chunks.append(ch)
    return chunks


class BackendJourneysTest(unittest.IsolatedAsyncioTestCase):
    def _make_agent(self, payment_mode: str = "deposit") -> HospitalAgent:
        settings = BackendSettings(
            mock_mode=True,
            sqlite_path=":memory:",
            hospital=HospitalConfig(payment_mode=payment_mode),  # type: ignore[arg-type]
        )
        repo = DatabaseRepository(settings)
        bus = MockEventBus()
        voice = MockVoiceService()
        return HospitalAgent(
            repo=repo,
            event_bus=bus,
            safety=MockSafetyService(),
            knowledge=MockKnowledgeService(),
            voice=voice,
            settings=settings,
        )

    async def test_journey1_new_patient_appointment_and_razorpay_webhook(self) -> None:
        agent = self._make_agent("deposit")
        sid = "j1_slot"

        c1 = await _collect_turn(agent, sid, "Hello")
        self.assertEqual(c1[-1].kind, "final")

        c2 = await _collect_turn(agent, sid, "I want to book a cardiology appointment")
        self.assertIn("mobile number", c2[-1].text.lower())

        c3 = await _collect_turn(
            agent, sid, "My name is Meera Joshi, phone 9833334444, dob 1994-08-19"
        )
        sess = await agent.repo.get_session(sid)
        assert sess is not None and sess.pending_otp is not None
        otp = sess.pending_otp
        # Agent must NEVER speak the OTP
        self.assertNotIn(otp, c3[-1].text)
        sms = await agent.repo.list_mock_messages(sid, channel="sms")
        self.assertEqual(len(sms), 1)
        self.assertIn(otp, sms[0]["body"])

        c4 = await _collect_turn(agent, sid, f"My OTP is {otp}")
        self.assertTrue(any(c.kind == "filler" for c in c4))
        self.assertIn("Dr. Ananya Rao", c4[-1].text)

        c5 = await _collect_turn(agent, sid, "Please book the first one")
        self.assertTrue(any(c.kind == "filler" for c in c5))
        sess = await agent.repo.get_session(sid)
        assert sess is not None
        self.assertEqual(sess.state, "PAYMENT_PENDING")
        wa_msgs = await agent.repo.list_mock_messages(sid, channel="whatsapp")
        self.assertEqual(len(wa_msgs), 1)

        # Confirm via shared payment handler (webhook path)
        result = await confirm_payment_transaction(
            agent.repo,
            agent.event_bus,
            agent.voice,
            session_id=sid,
            source="razorpay_webhook",
        )
        self.assertEqual(result["status"], "confirmed")
        sess = await agent.repo.get_session(sid)
        assert sess is not None
        self.assertEqual(sess.state, "CONFIRMED")
        spoken = agent.voice.for_session(sid)  # type: ignore[attr-defined]
        self.assertEqual(len(spoken), 1)
        self.assertIn("Payment received", spoken[0])

    async def test_journey1_bed_variant_and_staff_alert(self) -> None:
        agent = self._make_agent("deposit")
        sid = "j1_bed"

        await _collect_turn(agent, sid, "I need to book a semi-private bed")
        await _collect_turn(agent, sid, "9811112222")
        await _collect_turn(agent, sid, "1990-03-22")
        sess = await agent.repo.get_session(sid)
        assert sess is not None and sess.pending_otp is not None
        c_otp = await _collect_turn(agent, sid, sess.pending_otp)
        self.assertIn("Semi-Private", c_otp[-1].text)

        c_bed = await _collect_turn(agent, sid, "Confirm the first bed")
        self.assertIn("12 minutes", c_bed[-1].text)

        res = await confirm_payment_transaction(
            agent.repo,
            agent.event_bus,
            agent.voice,
            session_id=sid,
            source="simulate_button",
        )
        self.assertEqual(res["resource_type"], "bed")
        audits = await agent.repo.list_audit(sid)
        self.assertTrue(any(a.action == "bed_confirmed_staff_alert" for a in audits))

    async def test_journey2_hindi_english_reschedule(self) -> None:
        agent = self._make_agent("deposit")
        sid = "j2_resched"

        c1 = await _collect_turn(agent, sid, "Mera appointment reschedule karna hai", lang="hi-en")
        self.assertIn("number", c1[-1].text.lower())

        await _collect_turn(agent, sid, "9876543210", lang="hi-en")
        await _collect_turn(agent, sid, "1985-06-15", lang="hi-en")
        sess = await agent.repo.get_session(sid)
        assert sess is not None and sess.pending_otp is not None
        c_otp = await _collect_turn(agent, sid, sess.pending_otp, lang="hi-en")
        self.assertIn("appointment", c_otp[-1].text.lower())

        c_done = await _collect_turn(agent, sid, "Pehla slot kar do", lang="hi-en")
        self.assertIn("reschedule", c_done[-1].text.lower())
        sess = await agent.repo.get_session(sid)
        assert sess is not None
        self.assertEqual(sess.state, "CONFIRMED")

        old_slot = await agent.repo.get_slot("slot_genmed_1")
        assert old_slot is not None
        self.assertEqual(old_slot.status, "available")

    async def test_journey3_safety_bypass_escalation(self) -> None:
        agent = self._make_agent("deposit")
        sid = "j3_safety"

        c = await _collect_turn(agent, sid, "Mujhe seene mein tez dard aur saans nahi aa rahi", lang="hi-en")
        self.assertEqual(c[-1].kind, "final")
        sess = await agent.repo.get_session(sid)
        assert sess is not None
        self.assertEqual(sess.state, "ESCALATED")
        events = agent.event_bus.list_events(sid)  # type: ignore[attr-defined]
        self.assertTrue(any(e.type == "escalation" for e in events))

    async def test_verification_lock_and_max_attempts_and_pii_masking(self) -> None:
        agent = self._make_agent("deposit")
        sid = "sec_lock"

        for tool_name, args in [
            ("hold_slot", {"slot_id": "slot_cardio_1"}),
            ("hold_bed", {"bed_id": "bed_gen_101"}),
            ("create_payment_link", {"hold_id": "hold_x", "resource_type": "slot"}),
            ("reschedule_appointment", {"appointment_id": "apt_rajesh_1", "new_slot_id": "slot_cardio_1"}),
            ("cancel_appointment", {"appointment_id": "apt_rajesh_1"}),
            ("check_pharmacy", {}),
        ]:
            with self.assertRaises(ToolPermissionError):
                await agent.registry.call(sid, tool_name, args)

        # 3 failed DOB attempts escalate
        await _collect_turn(agent, sid, "Check my pharmacy prescription")
        await _collect_turn(agent, sid, "9876543210")
        await _collect_turn(agent, sid, "1999-01-01")
        await _collect_turn(agent, sid, "1999-01-02")
        c3 = await _collect_turn(agent, sid, "1999-01-03")
        sess = await agent.repo.get_session(sid)
        assert sess is not None
        self.assertEqual(sess.state, "ESCALATED")
        self.assertIn("staff", c3[-1].text.lower())

        # Verify phone/DOB never leak unmasked in events
        for ev in agent.event_bus.list_events(sid):  # type: ignore[attr-defined]
            dumped = json.dumps(ev.to_dict())
            self.assertNotIn("9876543210", dumped)
            self.assertNotIn("1999-01-01", dumped)

    async def test_bed_guardrails_and_state_machine_and_topic_stash(self) -> None:
        agent = self._make_agent("deposit")

        # Invalid FSM transition rejected in code
        sess = await agent.repo.get_or_create_session("fsm_bad")
        with self.assertRaises(InvalidStateTransition):
            await agent.fsm.transition(sess, "CONFIRMED", "illegal_jump")

        # ICU blocked immediately
        c_icu = await _collect_turn(agent, "bed_icu", "I need an ICU bed right away")
        self.assertEqual((await agent.repo.get_session("bed_icu")).state, "ESCALATED")  # type: ignore[union-attr]
        self.assertIn("ICU", c_icu[-1].text)

        # Amit Verma has no admission order -> blocked & escalated
        await _collect_turn(agent, "bed_amit", "I want to book a general bed")
        await _collect_turn(agent, "bed_amit", "9822223333")
        await _collect_turn(agent, "bed_amit", "1978-11-04")
        s_amit = await agent.repo.get_session("bed_amit")
        assert s_amit is not None and s_amit.pending_otp is not None
        c_amit = await _collect_turn(agent, "bed_amit", s_amit.pending_otp)
        self.assertIn("admission order", c_amit[-1].text.lower())
        self.assertEqual((await agent.repo.get_session("bed_amit")).state, "ESCALATED")  # type: ignore[union-attr]

        # Topic change stash & resume
        await _collect_turn(agent, "stash_1", "Book an appointment")
        await _collect_turn(agent, "stash_1", "9876543210")
        c_faq = await _collect_turn(agent, "stash_1", "What are visiting hours?")
        self.assertIn("Shall I continue", c_faq[-1].text)
        c_res = await _collect_turn(agent, "stash_1", "Yes please")
        self.assertIn("date of birth", c_res[-1].text.lower())

    async def test_hold_expiry_and_timeout_retry_and_payment_mode_none(self) -> None:
        agent = self._make_agent("none")
        sid = "none_mode"

        # Verify Rajesh and book with payment_mode = "none" -> confirms immediately
        await agent.registry.call(sid, "identify_by_phone", {"phone": "9876543210"})
        await agent.registry.call(sid, "verify_dob", {"dob": "1985-06-15"})
        await agent.registry.call(sid, "send_otp", {})
        sess = await agent.repo.get_session(sid)
        assert sess is not None and sess.pending_otp is not None
        await agent.registry.call(sid, "verify_otp", {"code": sess.pending_otp})

        pay = await agent.registry.call(sid, "hold_slot", {"slot_id": "slot_cardio_2"})
        res = await agent.registry.call(
            sid,
            "create_payment_link",
            {"hold_id": pay["hold_id"], "resource_type": "slot"},
        )
        self.assertTrue(res["confirmed_immediately"])

        # Timeout injection: 1 transient timeout triggers filler + successful retry
        agent.registry.inject_timeout("check_pharmacy", count=1)
        c_rx = await _collect_turn(agent, sid, "Check my pharmacy refill for Metformin")
        self.assertTrue(any(c.kind == "filler" for c in c_rx))
        self.assertIn("Metformin", c_rx[-1].text)

        # Hold expiry worker releases unpaid hold
        h = await agent.registry.call(sid, "hold_slot", {"slot_id": "slot_cardio_3"})
        assert h["ok"]
        worker = HoldExpiryWorker(agent.repo, agent.event_bus)
        released = await worker.run_once(now_ts=time.time() + 1000)
        self.assertEqual(len(released), 1)
        self.assertEqual((await agent.repo.get_slot("slot_cardio_3")).status, "available")  # type: ignore[union-attr]


class HttpWebhookApiTest(unittest.TestCase):
    def test_webhook_signature_and_simulate_endpoint(self) -> None:
        app = create_unified_app()
        client = TestClient(app)

        health = client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertTrue(health.json()["ok"])

        schemas = client.get("/api/tools/schemas")
        self.assertEqual(schemas.status_code, 200)
        self.assertGreaterEqual(len(schemas.json()["tools"]), 9)

        # Drive a booking via /api/agent/turn
        sid = "http_j1"
        client.post("/api/agent/turn", json={"session_id": sid, "text": "Book a cardiology appointment"})
        client.post(
            "/api/agent/turn",
            json={"session_id": sid, "text": "My name is Kunal Sen, phone 9844445555, dob 1992-05-10"},
        )
        sess_info = client.get(f"/api/sessions/{sid}").json()
        otp_body = sess_info["mock_messages"][0]["body"]
        otp = "".join(ch for ch in otp_body.split("OTP is ")[1][:6])
        client.post("/api/agent/turn", json={"session_id": sid, "text": otp})
        turn_hold = client.post("/api/agent/turn", json={"session_id": sid, "text": "Book the first slot"}).json()
        self.assertEqual(turn_hold["state"], "PAYMENT_PENDING")

        # Invalid signature rejected
        bad = client.post(
            "/webhooks/razorpay",
            json={"event": "payment.captured", "session_id": sid},
            headers={"X-Razorpay-Signature": "bad_sig"},
        )
        self.assertEqual(bad.status_code, 401)

        # Valid Razorpay HMAC signature confirms booking
        body = json.dumps({"event": "payment.captured", "session_id": sid}).encode("utf-8")
        sig = compute_razorpay_signature(body, "mock_webhook_secret")
        ok = client.post(
            "/webhooks/razorpay",
            content=body,
            headers={"X-Razorpay-Signature": sig, "Content-Type": "application/json"},
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["status"], "confirmed")

        # Simulate payment endpoint idempotently succeeds on confirmed hold
        sim = client.post("/webhooks/simulate-payment", json={"session_id": sid})
        self.assertEqual(sim.status_code, 200)
        self.assertEqual(sim.json()["status"], "confirmed")


if __name__ == "__main__":
    unittest.main()
