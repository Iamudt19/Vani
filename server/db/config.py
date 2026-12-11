from __future__ import annotations

from dataclasses import dataclass, field
import os
from typing import Literal

PaymentMode = Literal["deposit", "full", "none"]
DatabaseBackend = Literal["sqlite", "postgres"]
LLMProviderName = Literal["mock", "gemini", "openai", "groq"]
RazorpayMode = Literal["mock", "test"]


def _parse_csv_set(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class HospitalConfig:
    """Per-hospital payment and operational policy (never hard-coded in tools)."""

    hospital_id: str = "hosp_cassette_01"
    hospital_name: str = "Cassette Memorial Hospital"
    payment_mode: PaymentMode = "deposit"
    slot_deposit_inr: int = 200
    slot_full_inr: int = 800
    bed_deposit_inr: int = 5000
    bed_full_inr: int = 12000
    hold_ttl_seconds: int = 720  # 12 minutes
    dob_max_attempts: int = 3
    otp_max_attempts: int = 3
    otp_ttl_seconds: int = 300
    ai_bookable_wards: tuple[str, ...] = ("general", "semi_private", "private")
    human_only_wards: tuple[str, ...] = ("icu", "nicu", "isolation")

    def amount_for_resource(self, resource_type: str, custom_fee: int | None = None) -> int:
        if self.payment_mode == "none":
            return 0
        if resource_type == "bed":
            return self.bed_deposit_inr if self.payment_mode == "deposit" else (custom_fee or self.bed_full_inr)
        return self.slot_deposit_inr if self.payment_mode == "deposit" else (custom_fee or self.slot_full_inr)

    @classmethod
    def from_env(cls) -> HospitalConfig:
        mode_raw = os.getenv("HOSPITAL_PAYMENT_MODE", "deposit").strip().lower()
        payment_mode: PaymentMode = (
            mode_raw if mode_raw in ("deposit", "full", "none") else "deposit"  # type: ignore[assignment]
        )
        return cls(
            hospital_id=os.getenv("HOSPITAL_ID", "hosp_cassette_01"),
            hospital_name=os.getenv("HOSPITAL_NAME", "Cassette Memorial Hospital"),
            payment_mode=payment_mode,
            slot_deposit_inr=int(os.getenv("HOSPITAL_SLOT_DEPOSIT_INR", "200")),
            slot_full_inr=int(os.getenv("HOSPITAL_SLOT_FULL_INR", "800")),
            bed_deposit_inr=int(os.getenv("HOSPITAL_BED_DEPOSIT_INR", "5000")),
            bed_full_inr=int(os.getenv("HOSPITAL_BED_FULL_INR", "12000")),
            hold_ttl_seconds=int(os.getenv("HOLD_TTL_SECONDS", "720")),
            dob_max_attempts=int(os.getenv("DOB_MAX_ATTEMPTS", "3")),
            otp_max_attempts=int(os.getenv("OTP_MAX_ATTEMPTS", "3")),
            otp_ttl_seconds=int(os.getenv("OTP_TTL_SECONDS", "300")),
        )


@dataclass(frozen=True)
class BackendSettings:
    """Environment configuration for /server/db, /server/tools, and /server/agent."""

    mock_mode: bool = True
    db_backend: DatabaseBackend = "sqlite"
    sqlite_path: str = ":memory:"
    database_url: str = ""
    llm_provider: LLMProviderName = "mock"
    llm_model: str = "gemini-2.0-flash"
    llm_api_key: str = ""
    razorpay_mode: RazorpayMode = "mock"
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = "mock_webhook_secret"
    public_base_url: str = "http://localhost:8001"
    simulated_timeout_tools: frozenset[str] = field(default_factory=frozenset)
    simulated_error_tools: frozenset[str] = field(default_factory=frozenset)
    simulated_tool_delay_ms: int = 0
    hospital: HospitalConfig = field(default_factory=HospitalConfig)

    @classmethod
    def from_env(cls) -> BackendSettings:
        mock_mode = os.getenv("MOCK_MODE", "true").strip().lower() in ("1", "true", "yes")
        db_raw = os.getenv("DB_BACKEND", "sqlite").strip().lower()
        db_backend: DatabaseBackend = "postgres" if db_raw == "postgres" else "sqlite"
        llm_raw = os.getenv("AGENT_LLM_PROVIDER", "mock" if mock_mode else "gemini").strip().lower()
        llm_provider: LLMProviderName = (
            llm_raw if llm_raw in ("mock", "gemini", "openai", "groq") else "mock"  # type: ignore[assignment]
        )
        rz_raw = os.getenv("RAZORPAY_MODE", "mock").strip().lower()
        razorpay_mode: RazorpayMode = "test" if rz_raw == "test" else "mock"

        return cls(
            mock_mode=mock_mode,
            db_backend=db_backend,
            sqlite_path=os.getenv("SQLITE_DB_PATH", ":memory:"),
            database_url=os.getenv("DATABASE_URL", ""),
            llm_provider=llm_provider,
            llm_model=os.getenv("AGENT_LLM_MODEL", "gemini-2.0-flash"),
            llm_api_key=(
                os.getenv("GEMINI_API_KEY")
                or os.getenv("OPENAI_API_KEY")
                or os.getenv("GROQ_API_KEY")
                or ""
            ),
            razorpay_mode=razorpay_mode,
            razorpay_key_id=os.getenv("RAZORPAY_KEY_ID", ""),
            razorpay_key_secret=os.getenv("RAZORPAY_KEY_SECRET", ""),
            razorpay_webhook_secret=os.getenv("RAZORPAY_WEBHOOK_SECRET", "mock_webhook_secret"),
            public_base_url=os.getenv("PUBLIC_BASE_URL", "http://localhost:8001"),
            simulated_timeout_tools=_parse_csv_set(os.getenv("TOOL_SIMULATE_TIMEOUT")),
            simulated_error_tools=_parse_csv_set(os.getenv("TOOL_SIMULATE_ERROR")),
            simulated_tool_delay_ms=int(os.getenv("TOOL_SIMULATE_DELAY_MS", "0")),
            hospital=HospitalConfig.from_env(),
        )
