"""Tests for Razorpay Standard Web Checkout (/api/create-order & /api/verify-payment)."""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from server.db import HospitalConfig, HospitalRepository
from server.tools.razorpay_checkout import RazorpayAuthError
from server.voice.app import app, runtime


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
    return iso, orig


def _restore_repo(iso: HospitalRepository, orig):
    iso.close()
    (
        runtime.repo,
        runtime.tools.repo,
        runtime.agent.repo,
        runtime.payments._repo,
        runtime.escalation._repo,
        runtime.hold_worker._repo,
    ) = orig


def test_create_order_validation_and_error_handling() -> None:
    with TestClient(app) as client:
        # Minimum amount is 100 paise
        r_low = client.post("/api/create-order", json={"amount": 99, "currency": "INR", "receipt": "r1"})
        assert r_low.status_code == 400

        # Missing amount
        r_missing = client.post("/api/create-order", json={"currency": "INR"})
        assert r_missing.status_code == 400

        # Auth failure -> 401
        with patch("server.voice.app.create_razorpay_order", side_effect=RazorpayAuthError("bad key")):
            r_auth = client.post("/api/create-order", json={"amount": 50000, "currency": "INR"})
            assert r_auth.status_code == 401

        # Valid order creation (mocked upstream call)
        with patch(
            "server.voice.app.create_razorpay_order",
            return_value={"order_id": "order_test123", "amount": 50000, "currency": "INR", "receipt": "rcpt_1"},
        ):
            r_ok = client.post("/api/create-order", json={"amount": 50000, "currency": "INR", "receipt": "rcpt_1"})
            assert r_ok.status_code == 200
            data = r_ok.json()
            assert data == {"order_id": "order_test123", "amount": 50000, "currency": "INR"}


def test_verify_payment_signature_and_booking_commit(tmp_path: Path, monkeypatch) -> None:
    iso, orig = _swap_repo(tmp_path, "rzp.sqlite3")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_unit")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "unit_secret_123")
    try:
        with TestClient(app) as client:
            # Missing fields -> 400
            r_miss = client.post("/api/verify-payment", json={"razorpay_order_id": "order_1"})
            assert r_miss.status_code == 400

            # Invalid signature -> 400 and NOT verified
            r_bad = client.post(
                "/api/verify-payment",
                json={
                    "razorpay_order_id": "order_test_1",
                    "razorpay_payment_id": "pay_test_1",
                    "razorpay_signature": "0000deadbeef",
                },
            )
            assert r_bad.status_code == 400
            assert r_bad.json()["verified"] is False

            # Valid HMAC-SHA256(order_id|payment_id, secret) -> commits linked hold
            sid = "rzp-book-sess"
            iso.get_or_create_session(sid)
            chal = iso.start_patient_verification(sid, phone="9876543210", dob="1985-04-12")
            iso.verify_keypad_otp(sid, chal["otp_for_oob_delivery"])
            iso.update_session(
                sid,
                pending_action={
                    "token": "tok_1",
                    "action": "hold_slot",
                    "resource_id": "slot_sharma_10am",
                    "amount_inr": 500,
                    "summary": "Dr. Sharma",
                    "confirmed": True,
                },
            )
            hold = iso.claim_slot_hold(sid, "slot_sharma_10am")
            iso.link_external_payment_order(
                session_id=sid,
                hold_id=hold["hold_id"],
                order_id="order_valid_1",
                amount_inr=500,
                currency="INR",
            )

            sig = hmac.new(b"unit_secret_123", b"order_valid_1|pay_valid_1", hashlib.sha256).hexdigest()
            r_ok = client.post(
                "/api/verify-payment",
                json={
                    "razorpay_order_id": "order_valid_1",
                    "razorpay_payment_id": "pay_valid_1",
                    "razorpay_signature": sig,
                    "session_id": sid,
                },
            )
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert body["verified"] is True
            assert body["booking"]["outcome"] == "confirmed"
    finally:
        _restore_repo(iso, orig)
