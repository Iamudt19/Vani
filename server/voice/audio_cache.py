"""Pre-synthesized, in-memory cached audio for fillers (EN/HI) and safety responses."""

from __future__ import annotations

import asyncio
import itertools
from typing import Mapping

from .providers.base import TTSProvider
from .providers.mock_providers import synthesize_pcm16_tone

FILLER_TEXTS: Mapping[str, tuple[str, ...]] = {
    "en": (
        "One moment please.",
        "Let me check that for you right away.",
        "Just a second while I look that up.",
    ),
    "hi": (
        "Ji, ek second.",
        "Main abhi check kar rahi hoon.",
        "Kripya ek pal intezaar karein.",
    ),
}

SAFETY_SCRIPTS: Mapping[str, Mapping[str, str]] = {
    "emergency_cardiac": {
        "en": "This sounds like a medical emergency. Please call emergency services or go to the nearest emergency room immediately. I am alerting our on-duty nurse right now.",
        "hi": "Yeh medical emergency lag rahi hai. Kripya turant emergency services ko call karein ya sabse nazdeeki emergency room jayein. Main abhi duty nurse ko alert kar rahi hoon.",
    },
    "emergency_breathing": {
        "en": "Difficulty breathing needs urgent emergency care. Please seek emergency help or call an ambulance immediately. I am connecting your details to our clinical team now.",
        "hi": "Saans lene mein takleef emergency hai. Kripya turant ambulance ya emergency care lein. Main aapki jaankari abhi medical team ko bhej rahi hoon.",
    },
    "emergency_neuro": {
        "en": "These symptoms require immediate emergency attention. Please call emergency services right away. I am escalating this to our emergency desk now.",
        "hi": "Yeh lakshan turant emergency madad maangte hain. Kripya abhi emergency services ko call karein. Main emergency desk ko alert kar rahi hoon.",
    },
    "emergency_bleeding": {
        "en": "Severe bleeding requires immediate emergency care. Apply firm pressure if safe and call emergency services right now. I am alerting our staff.",
        "hi": "Zyada khoon behna emergency hai. Kripya turant emergency services ko call karein. Main hospital staff ko abhi alert kar rahi hoon.",
    },
    "urgent_crisis": {
        "en": "You are not alone, and immediate support is available. Please stay on the line while I connect you directly to a clinical counselor right now.",
        "hi": "Aap akele nahi hain, turant madad uplabdh hai. Kripya line par bane rahein, main aapko abhi counselor se jod rahi hoon.",
    },
    "default_emergency": {
        "en": "This may be an emergency. Please call emergency services or visit the nearest emergency department immediately. I am notifying our staff now.",
        "hi": "Yeh emergency ho sakti hai. Kripya turant emergency services se sampark karein. Main staff ko abhi suchit kar rahi hoon.",
    },
    "default_urgent": {
        "en": "This needs urgent clinical attention. I am escalating your call to our hospital desk right away.",
        "hi": "Iske liye turant doctor ya nurse ki madad zaroori hai. Main aapki call hospital desk par transfer kar rahi hoon.",
    },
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
            for phrase in phrases:
                pcm = await self._synth_one(phrase, lang, tts, use_provider, cancel_never, freq=480.0)
                self._fillers[lang].append((phrase, pcm))
            self._filler_cycle[lang] = itertools.cycle(range(len(self._fillers[lang])))

        for response_key, lang_map in SAFETY_SCRIPTS.items():
            for lang, script in lang_map.items():
                pcm = await self._synth_one(script, lang, tts, use_provider, cancel_never, freq=587.33)
                self._safety[(response_key, lang)] = pcm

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
        """Return (phrase, pcm16_bytes) for immediate zero-wait filler playback."""
        norm_lang = "hi" if lang.startswith("hi") else "en"
        items = self._fillers.get(norm_lang) or self._fillers["en"]
        if not items:
            phrase = FILLER_TEXTS[norm_lang][0]
            return phrase, synthesize_pcm16_tone(phrase, sample_rate=self._sample_rate, duration_ms=360)
        idx = next(self._filler_cycle[norm_lang])
        return items[idx]

    def get_safety(self, response_key: str, lang: str = "en") -> tuple[str, bytes]:
        """Return (script_text, pcm16_bytes) for the given safety response_key."""
        norm_lang = "hi" if lang.startswith("hi") else "en"
        script_map = SAFETY_SCRIPTS.get(response_key) or SAFETY_SCRIPTS["default_emergency"]
        text = script_map.get(norm_lang) or script_map["en"]
        pcm = self._safety.get((response_key, norm_lang)) or self._safety.get(("default_emergency", norm_lang))
        if pcm is None:
            pcm = synthesize_pcm16_tone(text, sample_rate=self._sample_rate, duration_ms=650, freq_hz=587.33)
        return text, pcm
