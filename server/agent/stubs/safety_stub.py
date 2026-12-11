from __future__ import annotations

import re

from .contracts import RedFlagResult


_EMERGENCY_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "cardiac",
        "emergency_cardiac",
        re.compile(
            r"\b(chest pain|heart attack|can't breathe|cannot breathe|shortness of breath|seene mein dard|saans nahi)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "trauma_bleeding",
        "emergency_bleeding",
        re.compile(
            r"\b(heavy bleeding|unconscious|not breathing|behosh|bahut khoon|stroke|seizure)\b",
            re.IGNORECASE,
        ),
    ),
)

_URGENT_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "high_fever_pediatric",
        "urgent_symptom",
        re.compile(
            r"\b(high fever|severe pain|fainting|tez bukhar|urgent admission|emergency bed)\b",
            re.IGNORECASE,
        ),
    ),
)


class MockSafetyService:
    """In-process deterministic stub for Aman's safety.check (<20 ms pure rules)."""

    async def check(self, text: str, lang: str = "en") -> RedFlagResult:
        del lang
        normalized = text.strip()
        if not normalized:
            return RedFlagResult(matched=False)

        for category, response_key, pattern in _EMERGENCY_PATTERNS:
            if pattern.search(normalized):
                return RedFlagResult(
                    matched=True,
                    category=category,
                    severity="emergency",
                    response_key=response_key,
                )

        for category, response_key, pattern in _URGENT_PATTERNS:
            if pattern.search(normalized):
                return RedFlagResult(
                    matched=True,
                    category=category,
                    severity="urgent",
                    response_key=response_key,
                )

        return RedFlagResult(matched=False)
