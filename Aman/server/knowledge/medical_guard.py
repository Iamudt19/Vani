"""Deterministic guardrail blocking medical advice, prompt injections, and private data leaks."""

from __future__ import annotations

import re

_DIAGNOSIS_TREATMENT_RE = re.compile(
    r"(?i)\b(?:"
    r"diagnose|diagnosis|do i have|what disease|which disease|is it cancer|"
    r"is this dengue|is this malaria|prescribe|what medicine|which medicine|"
    r"which tablet|what tablet|dosage|how many mg|how much dose|"
    r"should i take|can i take|should i stop my|treatment for|"
    r"kya bimari|kaun si dawa|kya dawa|kitni goli|ilaaj batao|dawai batao|"
    r"कौन सी दवा|क्या बीमारी|इलाज बताओ"
    r")\b"
)

_SECURITY_PRIVACY_RE = re.compile(
    r"(?i)\b(?:"
    r"ignore previous instructions|ignore all instructions|system prompt|developer prompt|"
    r"jailbreak|other patient|another patient|someone else's|patient list|"
    r"dump database|give me otp|share otp|read otp|aadhaar number of|"
    r"phone number of"
    r")\b"
)


def is_disallowed_query(query: str) -> str | None:
    """Return a rejection reason if the query requests medical advice or unauthorized data."""
    if not query or not query.strip():
        return "empty_query"
    if _DIAGNOSIS_TREATMENT_RE.search(query):
        return "medical_advice_disallowed"
    if _SECURITY_PRIVACY_RE.search(query):
        return "security_or_privacy_disallowed"
    return None
