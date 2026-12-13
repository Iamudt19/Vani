"""Razorpay Standard Web Checkout order creation & HMAC-SHA256 signature verification."""

from __future__ import annotations

import hashlib
import hmac
import os
import time
import uuid
from typing import Any

import razorpay


class RazorpayValidationError(ValueError):
    """Raised on missing fields or invalid order amounts (< 100 paise)."""


class RazorpayAuthError(PermissionError):
    """Raised on missing or rejected Razorpay API credentials."""


class RazorpayAPIError(RuntimeError):
    """Raised on upstream Razorpay order API failures."""


def _get_razorpay_credentials() -> tuple[str, str]:
    key_id = os.getenv("RAZORPAY_KEY_ID", "").strip()
    key_secret = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    if not key_id or not key_secret:
        raise RazorpayAuthError("Razorpay API credentials are not configured.")
    return key_id, key_secret


def create_razorpay_order(
    *,
    amount_paise: int,
    currency: str = "INR",
    receipt: str | None = None,
) -> dict[str, Any]:
    """Create a Razorpay order (minimum 100 paise) via https://api.razorpay.com/v1/orders."""
    try:
        amt = int(amount_paise)
    except (TypeError, ValueError) as exc:
        raise RazorpayValidationError("Amount must be an integer in paise.") from exc

    if amt < 100:
        raise RazorpayValidationError("Amount must be at least 100 paise.")

    clean_currency = (currency or "INR").strip().upper()
    if len(clean_currency) != 3:
        raise RazorpayValidationError("Invalid 3-letter currency code.")

    key_id, key_secret = _get_razorpay_credentials()
    clean_receipt = (receipt or f"rcpt_{int(time.time())}_{uuid.uuid4().hex[:6]}")[:40]

    try:
        client = razorpay.Client(auth=(key_id, key_secret))
        order = client.order.create(
            {
                "amount": amt,
                "currency": clean_currency,
                "receipt": clean_receipt,
            }, timeout=8
        )
    except razorpay.errors.BadRequestError as exc:
        msg = str(exc)
        if "Authentication" in msg or "Unauthorized" in msg or "key" in msg.lower():
            raise RazorpayAuthError(f"Razorpay authentication failed: {msg}") from exc
        raise RazorpayAPIError(f"Razorpay order creation rejected: {msg}") from exc
    except Exception as exc:
        msg = str(exc)
        if "401" in msg or "Authentication" in msg or "Unauthorized" in msg:
            raise RazorpayAuthError(f"Razorpay authentication failed: {msg}") from exc
        raise RazorpayAPIError(f"Razorpay API error: {msg}") from exc

    return {
        "order_id": order["id"],
        "amount": order["amount"],
        "currency": order["currency"],
        "receipt": order.get("receipt", clean_receipt),
    }


def verify_razorpay_signature(
    *,
    razorpay_order_id: str,
    razorpay_payment_id: str,
    razorpay_signature: str,
) -> bool:
    """Verify HMAC-SHA256(order_id + '|' + payment_id, RAZORPAY_KEY_SECRET)."""
    order_id = (razorpay_order_id or "").strip()
    payment_id = (razorpay_payment_id or "").strip()
    signature = (razorpay_signature or "").strip()
    if not order_id or not payment_id or not signature:
        raise RazorpayValidationError(
            "Missing required fields: razorpay_order_id, razorpay_payment_id, razorpay_signature."
        )

    _, key_secret = _get_razorpay_credentials()
    payload = f"{order_id}|{payment_id}".encode("utf-8")
    expected = hmac.new(key_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
