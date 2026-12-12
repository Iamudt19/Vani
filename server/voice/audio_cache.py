"""Pre-synthesized, in-memory cached audio for honest fillers (EN/HI) and safety responses."""

from __future__ import annotations

import asyncio
import itertools
from typing import Mapping

from server.safety import RESPONSE_SCRIPTS

from .providers.base import TTSProvider
from .providers.mock_providers import synthesize_pcm16_tone

FILLER_TEXTS: Mapping[str, tuple[str, ...]] = {
    "en": (
        "One moment, I'm checking the schedule.",
        "Let me check our live records for you.",
    ),
    "hi": (
        "Ek second, main live schedule check kar rahi hoon.",
        "Kripya ek pal rukiye, main check kar rahi hoon.",
    ),
}


class AudioCache:
    """Startup cache holding pre-synthesized PCM16 clips for zero-TTFB playback."""

    def __init__(self, *, sample_rate: int = 16000) -> None:
        self._sample_rate = sample_rate
        self._fillers: dict[str, list[tuple[str, bytes]]] = {"en": [], "hi": []}
        self._safety: dict[tuple[str, str], bytes] = {}
        self._filler_cycle = {"en": itertools.cycle([0]), "hi": itertools.cycle([0])}
        self._warmed = False

    @property
    def is_warmed(self) -> bool:
        return self._warmed

    async def warm(self, tts: TTSProvider | None = None, *, use_provider: bool = False) -> None:
        """Pre-synthesize all filler and safety audio clips at server startup."""
        cancel_never = asyncio.Event()
        self._fillers = {"en": [], "hi": []}
        self._safety = {}

        for lang, phrases in FILLER_TEXTS.items():
            for idx, phrase in enumerate(phrases):
                # When pre-warming neural TTS at startup, prioritize 1 clip per language to stay fast & non-blocking
                use_nn = use_provider and idx == 0
                pcm = await self._synth_one(phrase, lang, tts, use_nn, cancel_never, freq=480.0)
                self._fillers[lang].append((phrase, pcm))
                if use_nn:
                    await asyncio.sleep(0.05)
            self._filler_cycle[lang] = itertools.cycle(range(len(self._fillers[lang])))

        for response_key, lang_map in RESPONSE_SCRIPTS.items():
            if response_key == "none":
                continue
            for lang, script in lang_map.items():
                if not script:
                    continue
                use_nn = use_provider and response_key == "emergency_medical_108" and lang in {"en", "hi"}
                pcm = await self._synth_one(script, lang, tts, use_nn, cancel_never, freq=587.33)
                self._safety[(response_key, lang)] = pcm
                if use_nn:
                    await asyncio.sleep(0.05)

        self._warmed = True

    async def _synth_one(
        self,
        text: str,
        lang: str,
        tts: TTSProvider | None,
        use_provider: bool,
        cancel_event: asyncio.Event,
        *,
        freq: float,
    ) -> bytes:
        if use_provider and tts is not None:
            buf = bytearray()
            async for chunk in tts.synthesize_stream(text, lang, cancel_event):
                buf.extend(chunk)
            if buf:
                return bytes(buf)
        return synthesize_pcm16_tone(text, sample_rate=self._sample_rate, duration_ms=420, freq_hz=freq)

    def get_filler(self, lang: str = "en") -> tuple[str, bytes]:
        """Return (phrase, pcm16_bytes) for immediate zero-wait honest filler playback."""
        norm_lang = "hi" if lang.startswith("hi") else "en"
        items = self._fillers.get(norm_lang) or self._fillers["en"]
        if not items:
            phrase = FILLER_TEXTS[norm_lang][0]
            return phrase, synthesize_pcm16_tone(phrase, sample_rate=self._sample_rate, duration_ms=360)
        idx = next(self._filler_cycle[norm_lang])
        return items[idx]

    def get_safety(self, response_key: str, lang: str = "en") -> tuple[str, bytes]:
        """Return (script_text, pcm16_bytes) for Aman's RESPONSE_SCRIPTS key."""
        norm_lang = "hi-en" if lang == "hi-en" else ("hi" if lang.startswith("hi") else "en")
        script_map = RESPONSE_SCRIPTS.get(response_key) or RESPONSE_SCRIPTS["emergency_medical_108"]
        text = script_map.get(norm_lang) or script_map["en"]
        pcm = self._safety.get((response_key, norm_lang)) or self._safety.get((response_key, "en"))
        if pcm is None:
            pcm = synthesize_pcm16_tone(text, sample_rate=self._sample_rate, duration_ms=650, freq_hz=587.33)
        return text, pcm
