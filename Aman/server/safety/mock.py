"""Zero-dependency mock of /server/safety for teammates (Udit & Piyush)."""

from __future__ import annotations

from .types import RedFlagResult

_MOCK_KEYWORDS: dict[str, tuple[str, str]] = {
    "chest pain": ("chest_pain", "emergency_medical_108"),
    "seene mein dard": ("chest_pain", "emergency_medical_108"),
    "saans nahi aa rahi": ("breathing_difficulty", "emergency_medical_108"),
    "khoon beh raha hai": ("severe_bleeding", "emergency_medical_108"),
    "behosh": ("unconsciousness", "emergency_medical_108"),
    "stroke": ("stroke_signs", "emergency_medical_108"),
    "suicide": ("suicidal_ideation", "emergency_crisis_helpline"),
    "mock_emergency": ("chest_pain", "emergency_medical_108"),
}


async def mock_check(text: str, lang: str = "en") -> RedFlagResult:
    """Deterministic mock matching safety.check(text, lang) -> RedFlagResult."""
    del lang
    lowered = (text or "").lower()
    if "no chest pain" in lowered or "nahi hai" in lowered:
        return RedFlagResult(matched=False, category=None, severity=None, response_key="none")

    for kw, (category, response_key) in _MOCK_KEYWORDS.items():
        if kw in lowered:
            return RedFlagResult(
                matched=True,
                category=category,
                severity="emergency",
                response_key=response_key,
            )
    return RedFlagResult(matched=False, category=None, severity=None, response_key="none")
