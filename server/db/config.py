"""Database and hospital policy configuration for /server/db."""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

PaymentMode = Literal["deposit", "full", "none"]


@dataclass(frozen=True, slots=True)
class HospitalConfig:
    """Environment-driven database, security, and hospital billing configuration."""

    db_path: str = str(Path(__file__).resolve().with_name("vani_dev.sqlite3"))
    default_hospital_id: str = "hosp_main"
    timezone: str = "Asia/Kolkata"
    hold_ttl_seconds: int = 720
    bed_stale_threshold_seconds: int = 300
    payment_mode: PaymentMode = "deposit"
    deposit_amount_inr: int = 500
    currency: str = "INR"
    webhook_secret: str = "vani_dev_sandbox_webhook_secret_only"
    pii_hash_salt: str = "vani_dev_pii_salt"
    base_url: str = "http://127.0.0.1:8011"

    @classmethod
    def from_env(cls) -> HospitalConfig:
        raw_mode = os.getenv("HOSPITAL_PAYMENT_MODE", "deposit").strip().lower()
        mode: PaymentMode = raw_mode if raw_mode in {"deposit", "full", "none"} else "deposit"  # type: ignore[assignment]
        return cls(
            db_path=os.getenv("VANI_DB_PATH", str(Path(__file__).resolve().with_name("vani_dev.sqlite3"))).strip(),
            default_hospital_id=os.getenv("DEFAULT_HOSPITAL_ID", "hosp_main").strip(),
            timezone=os.getenv("HOSPITAL_TIMEZONE", "Asia/Kolkata").strip(),
            hold_ttl_seconds=int(os.getenv("HOLD_TTL_SECONDS", "720")),
            bed_stale_threshold_seconds=int(os.getenv("BED_STALE_THRESHOLD_SECONDS", "300")),
            payment_mode=mode,
            deposit_amount_inr=int(os.getenv("DEPOSIT_AMOUNT_INR", "500")),
            currency=os.getenv("HOSPITAL_CURRENCY", "INR").strip(),
            webhook_secret=os.getenv("PAYMENT_WEBHOOK_SECRET", "vani_dev_sandbox_webhook_secret_only").strip(),
            pii_hash_salt=os.getenv("PII_HASH_SALT", "vani_dev_pii_salt").strip(),
            base_url=os.getenv("VANI_PUBLIC_BASE_URL", "http://127.0.0.1:8011").strip(),
        )


def hash_phone(phone: str, salt: str = "vani_dev_pii_salt") -> str:
    """Normalize digits and produce deterministic keyed hash for lookup."""
    digits = "".join(ch for ch in phone if ch.isdigit())[-10:]
    return hmac.new(salt.encode("utf-8"), digits.encode("utf-8"), hashlib.sha256).hexdigest()


def mask_phone(phone: str) -> str:
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) < 2:
        return "***"
    return f"******{digits[-4:]}" if len(digits) >= 4 else f"***{digits[-2:]}"
