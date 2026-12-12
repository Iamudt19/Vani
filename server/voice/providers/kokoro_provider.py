"""Local soft neural TTS provider backed by Kokoro ONNX."""

from __future__ import annotations

import asyncio
import io
import os
import re
import threading
import wave
from pathlib import Path
from typing import Any, AsyncIterator

import numpy as np

from .base import TTSProvider

_VOICE_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_MODEL_PATH = _VOICE_DIR / "voice.onnx"
_DEFAULT_VOICES_PATH = _VOICE_DIR / "voices.bin"

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")

_KOKORO_CACHE: dict[tuple[str, str], Any] = {}
_KOKORO_LOAD_LOCK = threading.Lock()
_KOKORO_INFER_LOCK = threading.Lock()

KOKORO_VOICE_PRESETS: dict[str, str] = {
    "soft_warm": "Vani · Soft Warm (Blended)",
    "af_nicole": "Nicole · Whisper Soft",
    "af_bella": "Bella · Gentle Female",
    "af_sarah": "Sarah · Calm Clear",
    "hf_alpha": "Ananya · Hindi Soft",
    "am_michael": "Michael · Calm Male",
}


def kokoro_models_available(
    model_path: Path | None = None,
    voices_path: Path | None = None,
) -> bool:
    """Return True if local Kokoro ONNX files and kokoro_onnx package exist."""
    mp = model_path or _DEFAULT_MODEL_PATH
    vp = voices_path or _DEFAULT_VOICES_PATH
    if not (mp.is_file() and vp.is_file()):
        return False
    try:
        import kokoro_onnx  # noqa: F401
    except ImportError:
        return False
    return True


def _get_kokoro(model_path: Path, voices_path: Path) -> Any:
    key = (str(model_path.resolve()), str(voices_path.resolve()))
    with _KOKORO_LOAD_LOCK:
        inst = _KOKORO_CACHE.get(key)
        if inst is None:
            from kokoro_onnx import Kokoro

            inst = Kokoro(key[0], key[1])
            _KOKORO_CACHE[key] = inst
        return inst


def _soften_and_resample_pcm16(
    samples: np.ndarray,
    *,
    src_rate: int,
    dst_rate: int,
    softness_peak: float = 0.66,
    warmth_alpha: float = 0.58,
) -> bytes:
    """Resample float32 audio to dst_rate, tame harsh highs, soften peak gain, and encode PCM16."""
    if samples.size == 0:
        return b""

    arr = np.asarray(samples, dtype=np.float32).reshape(-1)

    # Gentle vectorized 2-tap warmth filter (reduces harsh sibilant edge at C speed)
    if arr.size > 2:
        smoothed = arr.copy()
        smoothed[1:] = warmth_alpha * arr[1:] + (1.0 - warmth_alpha) * arr[:-1]
        arr = smoothed

    # Resample 24 kHz -> 16 kHz (or configured pipeline sample rate) cleanly
    if src_rate != dst_rate and arr.size > 1:
        out_len = max(1, int(round(arr.size * (dst_rate / float(src_rate)))))
        x_old = np.linspace(0.0, 1.0, num=arr.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
        arr = np.interp(x_new, x_old, arr).astype(np.float32)

    # Soft headroom scaling (~ -3.6 dB) with gentle tanh knee to prevent harsh peaks
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak > 1e-5:
        scale = min(1.0, softness_peak / max(peak, 0.85))
        arr = np.tanh(arr * 1.1) * scale

    # Smooth 12 ms fade-in/out to prevent clicks between streamed clauses
    fade = min(int(dst_rate * 0.012), arr.size // 4)
    if fade > 1:
        ramp = np.linspace(0.0, 1.0, num=fade, dtype=np.float32)
        arr[:fade] *= ramp
        arr[-fade:] *= ramp[::-1]

    pcm = np.clip(arr * 32767.0, -32767.0, 32767.0).astype("<i2")
    return pcm.tobytes()


class KokoroTTSProvider:
    """Softer, warm local neural TTS implementing the async TTSProvider protocol."""

    name = "kokoro"

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        voice: str = "soft_warm",
        speed: float = 0.90,
        softness_peak: float = 0.66,
        model_path: Path | None = None,
        voices_path: Path | None = None,
    ) -> None:
        self._sample_rate = sample_rate
        self.voice = voice
        self.speed = max(0.75, min(1.15, float(speed)))
        self.softness_peak = max(0.35, min(0.95, float(softness_peak)))
        self._model_path = model_path or _DEFAULT_MODEL_PATH
        self._voices_path = voices_path or _DEFAULT_VOICES_PATH
        self._chunk_bytes = 1280  # 40 ms @ 16 kHz mono PCM16

    def set_voice_profile(self, *, voice: str | None = None, speed: float | None = None) -> None:
        if voice and voice in KOKORO_VOICE_PRESETS:
            self.voice = voice
        if speed is not None:
            self.speed = max(0.75, min(1.15, float(speed)))

    async def connect(self, session_id: str) -> None:
        _ = session_id
        await asyncio.to_thread(_get_kokoro, self._model_path, self._voices_path)

    def _resolve_voice_and_lang(self, kokoro: Any, text: str, lang: str, voice_override: str | None = None) -> tuple[Any, str]:
        selected = voice_override or self.voice
        has_devanagari = bool(_DEVANAGARI_RE.search(text))
        if has_devanagari or (lang.startswith("hi") and selected == "hf_alpha"):
            kokoro_lang = "hi"
            voice_name = selected if selected.startswith("h") else "hf_alpha"
            return voice_name, kokoro_lang

        kokoro_lang = "en-us"
        if selected == "soft_warm":
            # Blend whisper-soft Nicole (55%) + warm Bella (45%) for calm bedside tone
            try:
                blended = 0.55 * kokoro.get_voice_style("af_nicole") + 0.45 * kokoro.get_voice_style("af_bella")
                return blended, kokoro_lang
            except Exception:
                return "af_bella", kokoro_lang
        return selected, kokoro_lang

    def synthesize_pcm16_sync(
        self,
        text: str,
        lang: str = "en",
        *,
        voice: str | None = None,
        speed: float | None = None,
    ) -> bytes:
        cleaned = re.sub(r"\s+", " ", text).strip()
        if not cleaned:
            return b""
        kokoro = _get_kokoro(self._model_path, self._voices_path)
        voice_arg, kokoro_lang = self._resolve_voice_and_lang(kokoro, cleaned, lang, voice_override=voice)
        eff_speed = max(0.75, min(1.15, float(speed if speed is not None else self.speed)))
        with _KOKORO_INFER_LOCK:
            samples, src_rate = kokoro.create(
                cleaned,
                voice=voice_arg,
                speed=eff_speed,
                lang=kokoro_lang,
                sentence_pause=0.22,
                clause_pause=0.10,
            )
        return _soften_and_resample_pcm16(
            samples,
            src_rate=src_rate,
            dst_rate=self._sample_rate,
            softness_peak=self.softness_peak,
        )

    def render_wav_sync(
        self,
        text: str,
        lang: str = "en",
        *,
        voice: str | None = None,
        speed: float | None = None,
    ) -> bytes:
        pcm = self.synthesize_pcm16_sync(text, lang, voice=voice, speed=speed)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self._sample_rate)
            wf.writeframes(pcm)
        return buf.getvalue()

    async def synthesize_stream(
        self,
        text: str,
        lang: str,
        cancel_event: asyncio.Event,
    ) -> AsyncIterator[bytes]:
        if cancel_event.is_set() or not text.strip():
            return
        pcm = await asyncio.to_thread(self.synthesize_pcm16_sync, text, lang)
        if cancel_event.is_set() or not pcm:
            return
        for off in range(0, len(pcm), self._chunk_bytes):
            if cancel_event.is_set():
                return
            yield pcm[off : off + self._chunk_bytes]
            await asyncio.sleep(0.002)

    async def close(self) -> None:
        return None


def default_tts_provider_name() -> str:
    """Resolve default TTS provider: use cloud/explicit provider when set, else fast zero-latency mock+browser voice."""
    explicit = os.getenv("VOICE_TTS_PROVIDER", "auto").strip().lower()
    if explicit and explicit != "auto":
        return explicit
    return "mock"
