from __future__ import annotations

import re

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_HINGLISH_MARKERS = (
    "mera",
    "mujhe",
    "karna",
    "karni",
    "hai",
    "haan",
    "nahi",
    "chahiye",
    "batao",
    "bataiye",
    "kahan",
    "kab",
    "dard",
    "dawa",
    "davai",
    "samay",
    "kripya",
    "namaste",
    "dhanyawad",
    "shukriya",
    "baat",
    "insaan",
)

_GREETING_RE = re.compile(
    r"^\s*(hi|hello|hey|namaste|namaskar|good morning|good afternoon|good evening|hlo|helo)[!.\s]*$",
    re.IGNORECASE,
)

_HUMAN_HANDOFF_RE = re.compile(
    r"\b(talk to a person|speak to a person|human|real person|receptionist|operator|staff se baat|insaan se baat|connect me to staff|transfer to human)\b",
    re.IGNORECASE,
)

_THANKS_RE = re.compile(
    r"^\s*(thank you|thanks|thankyou|dhanyawad|shukriya|bye|goodbye|ok thanks|that's all|bas itna hi)[!.\s]*$",
    re.IGNORECASE,
)


def detect_language_mix(text: str, hint: str = "en") -> str:
    lower = (text or "").lower()
    if _DEVANAGARI_RE.search(text or "") or hint == "hi":
        return "hi"
    tokens = set(re.findall(r"[a-z]+", lower))
    if any(m in tokens for m in _HINGLISH_MARKERS) or hint == "hi-en":
        return "hi-en"
    return "en"


def is_greeting_only(text: str) -> bool:
    return bool(_GREETING_RE.match(text or ""))


def is_human_request(text: str) -> bool:
    return bool(_HUMAN_HANDOFF_RE.search(text or ""))


def is_closing_thanks(text: str) -> bool:
    return bool(_THANKS_RE.match(text or ""))


def greeting_reply(lang: str) -> str:
    if lang in ("hi", "hi-en"):
        return (
            "Namaste! Cassette Memorial Hospital mein aapka swagat hai. "
            "Main Vani hoon — appointment book karne, reschedule karne, bed ya pharmacy status ke liye kaise madad kar sakti hoon?"
        )
    return (
        "Hello! Welcome to Cassette Memorial Hospital. "
        "I am Vani — how can I help you today with booking an appointment, rescheduling, bed availability, or hospital information?"
    )


def closing_reply(lang: str) -> str:
    if lang in ("hi", "hi-en"):
        return "Aapka dhanyawad! Agar aapko aur kisi sahayata ki zaroorat ho toh zaroor batayein. Swasth rahein!"
    return "Thank you for calling Cassette Memorial Hospital. Please let me know if you need anything else. Take care!"
