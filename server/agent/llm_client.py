from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import re
from typing import Any
import urllib.request

from server.db.config import BackendSettings

_PHONE_EXTRACT_RE = re.compile(r"(?:\+?91[-\s]?)?([6-9]\d{9})\b")
_DOB_EXTRACT_RE = re.compile(r"\b(19\d{2}|20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b")
_OTP_EXTRACT_RE = re.compile(r"\b(\d{6})\b")
_SLOT_ID_RE = re.compile(r"\b(slot_[a-z0-9_]+)\b", re.IGNORECASE)
_BED_ID_RE = re.compile(r"\b(bed_[a-z0-9_]+)\b", re.IGNORECASE)
_TIME_EXTRACT_RE = re.compile(r"\b(\d{1,2}:\d{2})\b")
_EMAIL_EXTRACT_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")

_YES_RE = re.compile(r"\b(yes|yeah|yep|sure|okay|ok|continue|haan|ha|ji|karo|theek)\b", re.IGNORECASE)
_NO_RE = re.compile(r"\b(no|nope|nahi|cancel that|skip|stop)\b", re.IGNORECASE)


@dataclass
class ParsedTurn:
    intent: str
    department: str | None = None
    ward_type: str | None = None
    urgency: str = "planned"
    phone: str | None = None
    dob: str | None = None
    otp: str | None = None
    name: str | None = None
    email: str | None = None
    slot_id: str | None = None
    bed_id: str | None = None
    preferred_time: str | None = None
    choice_index: int | None = None
    medication: str | None = None
    affirmative: bool = False
    negative: bool = False


class MockLLMClient:
    """Fast zero-key deterministic NLU + bilingual template responder."""

    async def parse_turn(self, text: str, current_state: str, system_prompt: str) -> ParsedTurn:
        del system_prompt
        lower = (text or "").lower().strip()

        phone_m = _PHONE_EXTRACT_RE.search(text or "")
        dob_m = _DOB_EXTRACT_RE.search(text or "")
        otp_m = _OTP_EXTRACT_RE.search(text or "")
        slot_m = _SLOT_ID_RE.search(text or "")
        bed_m = _BED_ID_RE.search(text or "")
        time_m = _TIME_EXTRACT_RE.search(text or "")
        email_m = _EMAIL_EXTRACT_RE.search(text or "")

        dob_val: str | None = None
        if dob_m:
            dob_val = f"{dob_m.group(1)}-{int(dob_m.group(2)):02d}-{int(dob_m.group(3)):02d}"

        name_val = _extract_name(text)

        department: str | None = None
        for dept_kw, dept_name in (
            ("cardio", "Cardiology"),
            ("heart", "Cardiology"),
            ("dil", "Cardiology"),
            ("rao", "Cardiology"),
            ("general", "General Medicine"),
            ("physician", "General Medicine"),
            ("mehta", "General Medicine"),
            ("pediatric", "Pediatrics"),
            ("child", "Pediatrics"),
            ("bach", "Pediatrics"),
            ("iyer", "Pediatrics"),
            ("ortho", "Orthopedics"),
            ("bone", "Orthopedics"),
            ("knee", "Orthopedics"),
            ("deshmukh", "Orthopedics"),
        ):
            if dept_kw in lower:
                department = dept_name
                break

        ward_type: str | None = None
        for ward_kw, w_name in (
            ("icu", "icu"),
            ("nicu", "nicu"),
            ("isolation", "isolation"),
            ("semi-private", "semi_private"),
            ("semi private", "semi_private"),
            ("semi_private", "semi_private"),
            ("private", "private"),
            ("general ward", "general"),
            ("general bed", "general"),
        ):
            if ward_kw in lower:
                ward_type = w_name
                break

        urgency = "planned"
        if any(w in lower for w in ("emergency", "urgent", "immediately", "abhi", "turant")):
            urgency = "urgent"

        choice_index: int | None = None
        for idx_kw, idx in (
            ("first", 0),
            ("1st", 0),
            ("option 1", 0),
            ("pehla", 0),
            ("second", 1),
            ("2nd", 1),
            ("option 2", 1),
            ("doosra", 1),
            ("third", 2),
            ("3rd", 2),
            ("option 3", 2),
        ):
            if idx_kw in lower:
                choice_index = idx
                break

        medication: str | None = None
        for med in ("metformin", "atorvastatin", "amoxicillin"):
            if med in lower:
                medication = med
                break

        intent = _detect_intent(lower, current_state, ward_type)
        return ParsedTurn(
            intent=intent,
            department=department,
            ward_type=ward_type,
            urgency=urgency,
            phone=f"+91{phone_m.group(1)}" if phone_m else None,
            dob=dob_val,
            otp=otp_m.group(1) if otp_m else None,
            name=name_val,
            email=email_m.group(1) if email_m else None,
            slot_id=slot_m.group(1) if slot_m else None,
            bed_id=bed_m.group(1) if bed_m else None,
            preferred_time=time_m.group(1) if time_m else None,
            choice_index=choice_index,
            medication=medication,
            affirmative=bool(_YES_RE.search(lower)),
            negative=bool(_NO_RE.search(lower)),
        )


def _extract_name(text: str) -> str | None:
    patterns = (
        re.compile(r"(?:my name is|i am|this is|mera naam|naam)\s+([A-Za-z]+(?:\s+[A-Za-z]+){0,2})", re.IGNORECASE),
        re.compile(r"\bname\s*[:=-]\s*([A-Za-z]+(?:\s+[A-Za-z]+){0,2})", re.IGNORECASE),
    )
    for pat in patterns:
        m = pat.search(text or "")
        if m:
            candidate = m.group(1).strip()
            stop_words = {"booking", "reschedule", "appointment", "bed", "phone", "dob", "and", "with"}
            parts = [p for p in candidate.split() if p.lower() not in stop_words]
            if parts:
                return " ".join(parts[:3])
    return None


def _detect_intent(lower: str, current_state: str, ward_type: str | None) -> str:
    if any(k in lower for k in ("visiting hours", "opd hours", "timing", "parking", "location", "address", "insurance", "cashless", "fees", "kahan", "samay", "kab khulta")):
        return "FAQ"
    if any(k in lower for k in ("reschedule", "postpone", "change appointment", "badalna", "aage badha", "shift appointment")):
        return "RESCHEDULE"
    if any(k in lower for k in ("cancel", "radd")):
        return "CANCEL"
    if any(k in lower for k in ("pharmacy", "prescription", "refill", "medicine ready", "dawa", "davai")):
        return "PHARMACY"
    if ward_type is not None or any(k in lower for k in ("bed", "ward", "admission", "admit", "bistar")):
        return "BED_INFO"
    if any(k in lower for k in ("book", "appointment", "consult", "slot", "doctor", "milna")):
        return "BOOK"
    if any(k in lower for k in ("available", "availability", "schedule", "free slot")):
        return "AVAILABILITY"
    if current_state in ("IDENTIFY", "VERIFY_DOB", "VERIFY_OTP", "SLOT_SELECT", "HELD", "PAYMENT_PENDING"):
        return current_state
    return "UNKNOWN"


class LiveLLMClient:
    """Optional Gemini/OpenAI fast-LLM client with automatic fallback to MockLLMClient."""

    def __init__(self, settings: BackendSettings) -> None:
        self.settings = settings
        self.fallback = MockLLMClient()

    async def parse_turn(self, text: str, current_state: str, system_prompt: str) -> ParsedTurn:
        # Use structured deterministic extraction first; optionally enrich via Gemini if configured.
        parsed = await self.fallback.parse_turn(text, current_state, system_prompt)
        if parsed.intent != "UNKNOWN" or not self.settings.llm_api_key or self.settings.llm_provider != "gemini":
            return parsed

        try:
            classified = await asyncio.to_thread(self._classify_intent_gemini_sync, text, system_prompt)
            if classified in ("BOOK", "RESCHEDULE", "CANCEL", "BED_INFO", "PHARMACY", "FAQ", "AVAILABILITY"):
                parsed.intent = classified
        except Exception:
            pass
        return parsed

    def _classify_intent_gemini_sync(self, text: str, system_prompt: str) -> str:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.settings.llm_model}:generateContent?key={self.settings.llm_api_key}"
        )
        body = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": (
                                f"{system_prompt}\n"
                                "Classify caller intent into exactly one word from: "
                                "BOOK, RESCHEDULE, CANCEL, BED_INFO, PHARMACY, FAQ, AVAILABILITY, UNKNOWN.\n"
                                f"Caller: {text}"
                            )
                        }
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 16},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            raw = data["candidates"][0]["content"]["parts"][0]["text"].strip().upper()
            for candidate in ("BOOK", "RESCHEDULE", "CANCEL", "BED_INFO", "PHARMACY", "FAQ", "AVAILABILITY"):
                if candidate in raw:
                    return candidate
        return "UNKNOWN"
