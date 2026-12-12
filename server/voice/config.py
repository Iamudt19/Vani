"""Environment-driven configuration for /server/voice."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

VoiceMode = Literal["optimized", "naive"]


def _is_test_env() -> bool:
    return bool(
        (os.getenv("PYTEST_CURRENT_TEST") or "pytest" in sys.modules)
        and not os.getenv("VANI_ALLOW_LIVE_IN_TESTS")
    )


def _load_env_files() -> None:
    if _is_test_env():
        return
    voice_dir = Path(__file__).resolve().parent
    repo_root = voice_dir.parent.parent
    load_dotenv(repo_root / ".env", override=False)
    load_dotenv(voice_dir / ".env", override=False)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class VoiceConfig:
    """Configuration for the Pipecat voice pipeline and providers."""

    mode: VoiceMode = "optimized"
    stt_provider: str = "mock"
    tts_provider: str = "mock"
    use_mock_providers: bool = True

    endpoint_ms: float = 280.0
    semantic_eot_ms: float = 120.0
    filler_timeout_ms: float = 500.0
    barge_in_flush_ms: float = 100.0
    speculative_min_words: int = 3
    speculative_diff_threshold: float = 0.72

    sample_rate: int = 16000
    channels: int = 1

    deepgram_api_key: str = ""
    cartesia_api_key: str = ""
    cartesia_voice_id: str = "a0e99841-438c-4a64-b679-ae501e7d6091"
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = "21m00Tcm4TlvDq8ikWAM"
    kokoro_voice: str = "soft_warm"
    kokoro_speed: float = 0.90
    kokoro_softness: float = 0.66

    @classmethod
    def from_env(cls) -> VoiceConfig:
        """Load VoiceConfig from environment variables with safe zero-key defaults."""
        _load_env_files()
        from .providers.kokoro_provider import default_tts_provider_name

        mode_raw = os.getenv("VOICE_MODE", "optimized").strip().lower()
        mode: VoiceMode = "naive" if mode_raw == "naive" else "optimized"

        stt = os.getenv("VOICE_STT_PROVIDER", "mock").strip().lower()
        tts = default_tts_provider_name()
        deepgram_key = os.getenv("DEEPGRAM_API_KEY", "").strip()
        cartesia_key = os.getenv("CARTESIA_API_KEY", "").strip()
        eleven_key = os.getenv("ELEVENLABS_API_KEY", "").strip()

        force_mock = True if _is_test_env() else _env_bool("USE_MOCK_PROVIDERS", True)
        if force_mock:
            stt = "mock"
            tts = "mock"
        else:
            if stt == "deepgram" and not deepgram_key:
                stt = "mock"
            if tts == "cartesia" and not cartesia_key:
                tts = default_tts_provider_name()
            if tts == "elevenlabs" and not eleven_key:
                tts = default_tts_provider_name()

        return cls(
            mode=mode,
            stt_provider=stt,
            tts_provider=tts,
            use_mock_providers=force_mock,
            endpoint_ms=float(os.getenv("VOICE_ENDPOINT_MS", "280")),
            semantic_eot_ms=float(os.getenv("VOICE_SEMANTIC_EOT_MS", "120")),
            filler_timeout_ms=float(os.getenv("VOICE_FILLER_TIMEOUT_MS", "500")),
            barge_in_flush_ms=float(os.getenv("VOICE_BARGE_IN_FLUSH_MS", "100")),
            speculative_min_words=int(os.getenv("VOICE_SPECULATIVE_MIN_WORDS", "3")),
            speculative_diff_threshold=float(os.getenv("VOICE_SPECULATIVE_DIFF_THRESHOLD", "0.72")),
            sample_rate=int(os.getenv("VOICE_SAMPLE_RATE", "16000")),
            channels=int(os.getenv("VOICE_CHANNELS", "1")),
            deepgram_api_key=deepgram_key,
            cartesia_api_key=cartesia_key,
            cartesia_voice_id=os.getenv(
                "CARTESIA_VOICE_ID", "a0e99841-438c-4a64-b679-ae501e7d6091"
            ).strip(),
            elevenlabs_api_key=eleven_key,
            elevenlabs_voice_id=os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM").strip(),
            kokoro_voice=os.getenv("VOICE_KOKORO_VOICE", "soft_warm").strip() or "soft_warm",
            kokoro_speed=float(os.getenv("VOICE_KOKORO_SPEED", "0.90")),
            kokoro_softness=float(os.getenv("VOICE_KOKORO_SOFTNESS", "0.66")),
        )
