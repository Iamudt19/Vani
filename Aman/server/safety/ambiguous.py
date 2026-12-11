"""Separate non-blocking LLM classifier for AMBIGUOUS symptoms.

Runs asynchronously alongside or after the deterministic fast path so it never delays
the <20 ms safety check or the ~1.2 s first-audio latency budget.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
import os
import time
from typing import Protocol
import urllib.request

from .normalizer import normalize_text
from .types import AmbiguousResult

_AMBIGUOUS_CUES: tuple[str, ...] = (
    "feeling weird",
    "really weird",
    "feeling strange",
    "really dizzy",
    "feeling dizzy",
    "dizzy and weak",
    "lightheaded",
    "fever since",
    "high fever",
    "severe stomach pain",
    "abdominal pain",
    "feeling uneasy",
    "not feeling well",
    "something is wrong",
    "not feeling right",
    "ajeeb sa lag raha",
    "ajeeb lag raha",
    "chakkar aa raha",
    "chakkar aa rahe",
    "bahut kamzori",
    "tez bukhar",
    "pet mein bahut dard",
    "ghabrahat ho rahi",
    "तबीयत बहुत खराब",
    "चक्कर आ रहे",
    "तेज बुखार",
    "अजीब सा लग रहा",
)

_ROUTINE_EXCLUSIONS: tuple[str, ...] = (
    "book an appointment",
    "book appointment",
    "reschedule",
    "cancel",
    "visiting hours",
    "opd timing",
    "bed availability",
    "pharmacy",
    "billing",
    "report status",
)


class AmbiguousLLMProvider(Protocol):
    """Provider interface for ambiguous-symptom classification."""

    name: str

    async def classify(self, text: str, lang: str) -> AmbiguousResult:
        """Classify whether an input describes ambiguous/non-specific clinical distress."""
        ...


class MockAmbiguousLLMProvider:
    """Zero-key mock provider simulating an LLM classifier for ambiguous symptoms."""

    name = "mock"

    async def classify(self, text: str, lang: str = "en") -> AmbiguousResult:
        del lang
        start = time.perf_counter()
        norm = normalize_text(text)
        if not norm or any(r in norm for r in _ROUTINE_EXCLUSIONS):
            return AmbiguousResult(
                is_ambiguous=False,
                reason=None,
                confidence=0.92,
                provider=self.name,
                latency_ms=(time.perf_counter() - start) * 1000,
            )

        for cue in _AMBIGUOUS_CUES:
            if cue in norm:
                return AmbiguousResult(
                    is_ambiguous=True,
                    reason=f"ambiguous_symptom:{cue}",
                    confidence=0.84,
                    urgency="urgent",
                    response_key="urgent_triage_nurse",
                    provider=self.name,
                    latency_ms=(time.perf_counter() - start) * 1000,
                )

        return AmbiguousResult(
            is_ambiguous=False,
            reason=None,
            confidence=0.88,
            provider=self.name,
            latency_ms=(time.perf_counter() - start) * 1000,
        )


class OpenAICompatibleAmbiguousProvider:
    """Optional external LLM classifier behind .env configuration (stdlib HTTP, no extra deps)."""

    name = "openai_compatible"

    def __init__(self, api_key: str, model: str = "gpt-4o-mini", base_url: str = "https://api.openai.com/v1") -> None:
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")

    def _call_sync(self, text: str, lang: str) -> AmbiguousResult:
        start = time.perf_counter()
        payload = {
            "model": self._model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You classify whether a hospital caller's utterance expresses an ambiguous or worrying "
                        "symptom that warrants a gentle triage-nurse handoff (without diagnosing). "
                        'Return JSON: {"is_ambiguous": bool, "reason": str|null, "confidence": float}.'
                    ),
                },
                {"role": "user", "content": f"lang={lang}; text={text}"},
            ],
        }
        req = urllib.request.Request(
            f"{self._base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = json.loads(body["choices"][0]["message"]["content"])
        return AmbiguousResult(
            is_ambiguous=bool(content.get("is_ambiguous", False)),
            reason=content.get("reason"),
            confidence=float(content.get("confidence", 0.5)),
            urgency="urgent",
            response_key="urgent_triage_nurse",
            provider=self.name,
            latency_ms=(time.perf_counter() - start) * 1000,
        )

    async def classify(self, text: str, lang: str = "en") -> AmbiguousResult:
        return await asyncio.to_thread(self._call_sync, text, lang)


def get_ambiguous_provider() -> AmbiguousLLMProvider:
    """Resolve provider from .env, defaulting safely to MockAmbiguousLLMProvider."""
    mock_mode = os.getenv("MOCK_MODE", "true").lower() == "true"
    provider_name = os.getenv("AMBIGUOUS_CLASSIFIER_PROVIDER", "mock").lower()
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not mock_mode and provider_name != "mock" and api_key:
        return OpenAICompatibleAmbiguousProvider(
            api_key=api_key,
            model=os.getenv("AMBIGUOUS_CLASSIFIER_MODEL", "gpt-4o-mini"),
            base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        )
    return MockAmbiguousLLMProvider()


async def classify_ambiguous(
    text: str,
    lang: str = "en",
    provider: AmbiguousLLMProvider | None = None,
    timeout_ms: int | None = None,
) -> AmbiguousResult:
    """Run the ambiguous-symptom classifier with a bounded timeout and safe fallback."""
    active_provider = provider or get_ambiguous_provider()
    budget_ms = timeout_ms or int(os.getenv("AMBIGUOUS_CLASSIFIER_TIMEOUT_MS", "800"))
    try:
        return await asyncio.wait_for(active_provider.classify(text, lang), timeout=budget_ms / 1000.0)
    except Exception:
        return AmbiguousResult(is_ambiguous=False, reason=None, confidence=0.0, provider=active_provider.name)


def schedule_ambiguous_check(
    text: str,
    lang: str,
    on_ambiguous: Callable[[AmbiguousResult], Awaitable[None]] | None = None,
    provider: AmbiguousLLMProvider | None = None,
) -> asyncio.Task[AmbiguousResult]:
    """Launch the ambiguous classifier as a non-blocking background task."""

    async def _runner() -> AmbiguousResult:
        res = await classify_ambiguous(text, lang, provider=provider)
        if res.is_ambiguous and on_ambiguous is not None:
            await on_ambiguous(res)
        return res

    return asyncio.create_task(_runner())
