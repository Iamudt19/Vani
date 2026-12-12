"""Mock deterministic safety.check stub consumed by /server/voice.

Pure rule matching (<20 ms) covering English and Hindi/Hinglish red flags.
Replaced by /server/safety once integrated via /contracts.
"""

from __future__ import annotations

import re

from .types import RedFlagResult

_RULES: tuple[tuple[re.Pattern[str], str, str, str], ...] = (
    (
        re.compile(
            r"\b(chest pain|heart attack|tightness in chest|seene mein dard|chhati mein dard)\b",
            re.IGNORECASE,
        ),
        "cardiac",
        "emergency",
        "emergency_cardiac",
    ),
    (
        re.compile(
            r"\b(can'?t breathe|cannot breathe|difficulty breathing|shortness of breath|saans nahi|saans lene mein)\b",
            re.IGNORECASE,
        ),
        "respiratory",
        "emergency",
        "emergency_breathing",
    ),
    (
        re.compile(
            r"\b(unconscious|not waking up|fainted|behosh|stroke|face drooping|slurred speech)\b",
            re.IGNORECASE,
        ),
        "neurological",
        "emergency",
        "emergency_neuro",
    ),
    (
        re.compile(
            r"\b(heavy bleeding|severe bleeding|won'?t stop bleeding|bahut khoon)\b",
            re.IGNORECASE,
        ),
        "trauma_bleeding",
        "emergency",
        "emergency_bleeding",
    ),
    (
        re.compile(
            r"\b(suicide|kill myself|self harm|overdose|zeher)\b",
            re.IGNORECASE,
        ),
        "self_harm",
        "urgent",
        "urgent_crisis",
    ),
)


class StubSafetyChecker:
    """Zero-dependency deterministic mock implementing SafetyChecker."""

    def check(self, text: str, lang: str = "en") -> RedFlagResult:
        """Match red-flag patterns in <1 ms; lang kept for contract parity."""
        _ = lang
        normalized = text.strip()
        if not normalized:
            return RedFlagResult(matched=False)

        for pattern, category, severity, response_key in _RULES:
            if pattern.search(normalized):
                return RedFlagResult(
                    matched=True,
                    category=category,
                    severity=severity,  # type: ignore[arg-type]
                    response_key=response_key,
                )

        return RedFlagResult(matched=False)


_DEFAULT_CHECKER = StubSafetyChecker()


def check(text: str, lang: str = "en") -> RedFlagResult:
    """Module-level convenience matching `safety.check(text, lang)`."""
    return _DEFAULT_CHECKER.check(text, lang)
