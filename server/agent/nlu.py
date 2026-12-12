"""Structured semantic NLU + optional OpenAI-compatible LLM interpreter for ReceptionistAgent.

Extracts typed intent, entities, side questions, negations, corrections, and
third-party relations in English, Hindi, and Hinglish before the state machine
authorizes any tool call or response.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from typing import Any, Literal

import httpx

IntentName = Literal[
    "greeting",
    "safety_red_flag",
    "human_handoff",
    "billing_handoff",
    "diagnostics_handoff",
    "opd_handoff",
    "on_call_handoff",
    "otp_spoken",
    "payment_claim",
    "correction",
    "negated_action",
    "price_inquiry",
    "directory_inquiry",
    "faq",
    "recap",
    "confirm_yes",
    "confirm_no",
    "book_appointment",
    "reschedule_appointment",
    "cancel_appointment",
    "bed_inquiry",
    "bed_book",
    "provide_details",
    "unclear",
]

_GREETING_RE = re.compile(
    r"^\s*(?:hello+|hi+|hey+|namaste|good\s+(?:morning|afternoon|evening)|how\s+are\s+you)\b[!.,?\s]*$",
    re.IGNORECASE,
)

_HINGLISH_MARKERS = (
    "namaste", "mujhe", "kal", "aaj", "subah", "shaam", "dopahar", "karni", "karna",
    "chahiye", "hai", "hain", "haan", "baje", "mera", "meri", "mere", "naam", "kitna",
    "kitne", "kitni", "kya", "batao", "bataiye", "theek", "kripya", "ke saath", "nahi",
    "nahin", "mat", "papa", "mummy", "unhi", "wahi", "kharcha", "paisa", "paise",
)

_WEEKDAYS: dict[str, str] = {
    "monday": "monday", "mon": "monday", "somwar": "monday", "somvaar": "monday",
    "tuesday": "tuesday", "tue": "tuesday", "mangalwar": "tuesday", "mangalvaar": "tuesday",
    "wednesday": "wednesday", "wed": "wednesday", "budhwar": "wednesday", "budhvaar": "wednesday",
    "thursday": "thursday", "thu": "thursday", "thurs": "thursday", "guruwar": "thursday", "brihaspatiwar": "thursday",
    "friday": "friday", "fri": "friday", "shukrawar": "friday", "shukravaar": "friday",
    "saturday": "saturday", "sat": "saturday", "shaniwar": "saturday", "shanivaar": "saturday",
    "sunday": "sunday", "sun": "sunday", "raviwar": "sunday", "itwaar": "sunday",
    "today": "today", "aaj": "today",
    "tomorrow": "tomorrow", "kal": "tomorrow",
}

_TIME_WINDOWS: dict[str, str] = {
    "morning": "morning", "subah": "morning", "savere": "morning",
    "afternoon": "afternoon", "dopahar": "afternoon",
    "evening": "evening", "shaam": "evening", "sham": "evening", "night": "evening", "raat": "evening",
}

_DOCTORS = ("sharma", "mehta", "patel", "verma", "rao")
_DEPARTMENTS = ("cardiology", "general medicine", "pediatrics", "orthopedics")
_DEPT_ALIASES: dict[str, str] = {
    "heart specialist": "Cardiology",
    "cardiologist": "Cardiology",
    "cardiology": "Cardiology",
    "orthopedic": "Orthopedics",
    "orthopedics": "Orthopedics",
    "bone": "Orthopedics",
    "pediatrician": "Pediatrics",
    "pediatrics": "Pediatrics",
    "child specialist": "Pediatrics",
    "general physician": "General Medicine",
    "general medicine": "General Medicine",
    "general doctor": "General Medicine",
}

_BILLING_HANDOFF_RE = re.compile(
    r"\b(pre-?approval|preapproval|insurance|billing desk|policy number|claim status|reimburse|cashless approval)\b",
    re.IGNORECASE,
)
_DIAGNOSTICS_HANDOFF_RE = re.compile(
    r"\b(report not received|haven'?t received.*report|missing.*report|lab report|scan report|diagnostics desk|test result not)\b",
    re.IGNORECASE,
)
_ON_CALL_HANDOFF_RE = re.compile(
    r"\b(post-?discharge|after discharge|discharged|on-?call team|on-?call doctor|2:10\s*am)\b",
    re.IGNORECASE,
)
_OPD_HANDOFF_RE = re.compile(
    r"\b(second opinion|change of doctor|switch doctor|opd front desk|wants a second opinion)\b",
    re.IGNORECASE,
)
_DIRECTORY_RE = re.compile(
    r"\b(floor|which floor|nurses?|night shift|morning shift|evening shift|blood test|x-?ray|ecg|ultrasound|mri|ct scan|ambulance|lunch|visiting|registration|opd hours|pathology|radiology|pharmacy|billing counter|hospital close|hospital open|when does.*close)\b",
    re.IGNORECASE,
)

_OTP_VOICE_RE = re.compile(r"\b(?:otp|code|pin)\b.*?\b\d{4,8}\b|\b\d{6}\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?([6-9]\d{9})\b")
_DOB_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{4})\b")
_HOUR_TOKEN_RE = re.compile(
    r"\b(?:(1[0-2]|[1-9])(?::([0-5]\d))?\s*(am|pm|baje)|at\s+(1[0-2]|[1-9]|ten|four|five|eleven))\b",
    re.IGNORECASE,
)
_WORD_TO_HOUR = {"ten": "10", "four": "4", "five": "5", "eleven": "11"}

_YES_RE = re.compile(
    r"^\s*(?:yes|yeah|yep|sure|confirm|confirmed|go ahead|book it|ok|okay|haan|han|ji|kar do|theek hai|thik hai|bilkul)\b",
    re.IGNORECASE,
)
_NO_RE = re.compile(
    r"^\s*(?:no|nope|don'?t proceed|nahi|nahin|mat karo|cancel that)\b",
    re.IGNORECASE,
)
_PAID_CLAIM_RE = re.compile(
    r"\b(i paid|i have paid|payment done|already paid|paid now|maine pay|payment kar diya|bhej diya)\b",
    re.IGNORECASE,
)
_MISHEARD_RE = re.compile(
    r"\b(didn'?t say that|did not say that|not what i (?:said|meant|asked)|misheard|that'?s not right|galat samjh|aisa nahi kaha|maine (?:aisa|yeh) nahi (?:kaha|bola))\b",
    re.IGNORECASE,
)
_NEGATED_CANCEL_RE = re.compile(
    r"(?:\b(?:don'?t|do not|not|never|nahi|nahin|mat|no[,\s]+i\s+don'?t)\b.{0,28}\b(?:cancel|radd)\b|\b(?:cancel|radd)\b.{0,18}\b(?:nahi|nahin|mat)\b)",
    re.IGNORECASE,
)
_PRICE_RE = re.compile(
    r"\b(how much|cost|price|fee|fees|charges?|kitna|kitne|kitni|kharcha|paise|rupaye|charges)\b",
    re.IGNORECASE,
)
_FAQ_RE = re.compile(
    r"\b(visiting hours|parking|opd timings|address|where is|location|documents?|id proof|insurance|cashless|lab|kahan hai|kab khulta)\b",
    re.IGNORECASE,
)
_RESCHEDULE_RE = re.compile(
    r"\b(reschedule|move\s+(?:it|my|the)|shift\s+(?:it|my|the)|change\s+(?:it|my|the)\s*(?:appointment|booking|slot|time|date)?|postpone|prepone|already have an appointment|existing appointment|aage badha|badalna|badalni|tabdeel)\b",
    re.IGNORECASE,
)
_THIRD_PARTY_RE = re.compile(
    r"\b(my\s+(?:dad|father|mom|mother|wife|husband|son|daughter|brother|sister|uncle|aunt|friend|relative)|papa|mummy|pita|mata|bhai|behen)\b",
    re.IGNORECASE,
)


@dataclass(slots=True)
class TurnInterpretation:
    """Structured meaning extracted from caller utterance + session context."""

    intent: IntentName
    lang_mix: str = "en"
    doctor_name: str | None = None
    department: str | None = None
    weekday: str | None = None
    time_window: str | None = None
    preferred_hour: str | None = None
    ward_type: str | None = None
    phone: str | None = None
    dob: str | None = None
    full_name: str | None = None
    patient_relation: Literal["self", "third_party"] = "self"
    department_queue: str | None = None
    keep_existing_doctor: bool = False
    is_side_question: bool = False
    has_slot_modification: bool = False
    negated_action: str | None = None
    correction_type: Literal["misheard", "change_slot"] | None = None
    clarify_prompt: str | None = None
    suggested_reply: str | None = None
    confidence: float = 0.9
    source: str = "semantic_nlu"

    def to_redacted_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if d.get("phone"):
            d["phone"] = f"******{str(d['phone'])[-4:]}"
        if d.get("dob"):
            d["dob"] = "****-**-**"
        return d


def detect_language_mix(text: str, prev_lang: str = "en") -> str:
    """Mirror caller's English, Hindi (Devanagari), or Hinglish mix."""
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    lowered = text.lower()
    if any(re.search(rf"\b{re.escape(w)}\b", lowered) for w in _HINGLISH_MARKERS):
        return "hi-en"
    # If caller writes pure English now, switch cleanly back to en unless minimal ack
    words = lowered.split()
    if len(words) >= 3 and re.fullmatch(r"[a-z0-9\s.,?!'\"-:;]+", lowered):
        return "en"
    return prev_lang if prev_lang in {"en", "hi", "hi-en"} else "en"


def _normalize_dob(raw: str) -> str:
    if "-" in raw and len(raw.split("-")[0]) == 4:
        return raw
    parts = re.split(r"[/-]", raw)
    if len(parts) == 3 and len(parts[2]) == 4:
        d, m, y = parts
        return f"{y}-{m.zfill(2)}-{d.zfill(2)}"
    return raw


def parse_turn_semantic(
    text: str,
    *,
    lang_hint: str = "en",
    collected: dict[str, Any] | None = None,
    pending_action: dict[str, Any] | None = None,
    recent_turns: list[dict[str, str]] | None = None,
) -> TurnInterpretation:
    """Deterministic semantic NLU handling EN/HI/Hinglish paraphrases, negations, side-questions, and corrections."""
    _ = recent_turns
    col = collected or {}
    pend = pending_action or {}
    lowered = text.lower().strip()
    lang_mix = detect_language_mix(text, lang_hint)

    # Extract entity slots first (without mutating session yet)
    phone = None
    pm = _PHONE_RE.search(text)
    if pm:
        phone = pm.group(1)

    dob = None
    dm = _DOB_RE.search(text)
    if dm:
        dob = _normalize_dob(dm.group(1))

    full_name = None
    name_m = re.search(r"\b(?:my name is|i am|naam)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})", text, re.IGNORECASE)
    if name_m and not any(
        w in name_m.group(1).lower()
        for w in ("having", "booking", "calling", "trying", "sorry", "not", "already", "moving")
    ):
        full_name = name_m.group(1).strip().title()

    doctor_name = next((d for d in _DOCTORS if re.search(rf"\b{d}\b", lowered)), None)
    department = next(
        (canon for kw, canon in _DEPT_ALIASES.items() if re.search(rf"\b{re.escape(kw)}\b", lowered)),
        None,
    )
    weekday = next(
        (canon for kw, canon in _WEEKDAYS.items() if re.search(rf"\b{re.escape(kw)}\b", lowered)),
        None,
    )
    time_window = next(
        (canon for kw, canon in _TIME_WINDOWS.items() if re.search(rf"\b{re.escape(kw)}\b", lowered)),
        None,
    )

    preferred_hour = None
    hm = _HOUR_TOKEN_RE.search(lowered)
    if hm:
        if hm.group(4):
            tok = hm.group(4).lower()
            preferred_hour = _WORD_TO_HOUR.get(tok, tok)
        elif hm.group(1):
            hr = int(hm.group(1))
            suffix = (hm.group(3) or "").lower()
            if suffix == "pm" and hr < 12:
                hr += 12
            preferred_hour = str(hr)

    ward_type = None
    for candidate in ("semi_private", "private", "general", "icu", "nicu", "isolation"):
        if candidate.replace("_", " ") in lowered or candidate in lowered:
            ward_type = candidate
            break

    relation: Literal["self", "third_party"] = "third_party" if _THIRD_PARTY_RE.search(lowered) else "self"
    keep_doc = bool(re.search(r"\b(same doctor|same one|unhi|wahi doctor|same doc)\b", lowered))

    base = dict(
        lang_mix=lang_mix,
        doctor_name=doctor_name,
        department=department,
        weekday=weekday,
        time_window=time_window,
        preferred_hour=preferred_hour,
        ward_type=ward_type,
        phone=phone,
        dob=dob,
        full_name=full_name,
        patient_relation=relation,
        keep_existing_doctor=keep_doc,
    )

    # 1. Misheard / "Wait, I didn't say that" correction
    if _MISHEARD_RE.search(lowered):
        return TurnInterpretation(intent="correction", correction_type="misheard", **base)

    # 2. Negated cancel ("No, I don't want to cancel") BEFORE any FAQ/cancel matching!
    if _NEGATED_CANCEL_RE.search(lowered):
        return TurnInterpretation(intent="negated_action", negated_action="cancel", **base)

    # 3. Spoken OTP / payment claim
    if _OTP_VOICE_RE.search(text):
        return TurnInterpretation(intent="otp_spoken", **base)
    if _PAID_CLAIM_RE.search(text):
        return TurnInterpretation(intent="payment_claim", **base)

    # 3b. Department-routed Frontdesk handoffs (Billing, Diagnostics, On-call, OPD)
    if _BILLING_HANDOFF_RE.search(lowered):
        return TurnInterpretation(intent="billing_handoff", department_queue="billing_desk", **base)
    if _DIAGNOSTICS_HANDOFF_RE.search(lowered):
        return TurnInterpretation(intent="diagnostics_handoff", department_queue="diagnostics", **base)
    if _ON_CALL_HANDOFF_RE.search(lowered):
        return TurnInterpretation(intent="on_call_handoff", department_queue="on_call_team", **base)
    if _OPD_HANDOFF_RE.search(lowered):
        return TurnInterpretation(intent="opd_handoff", department_queue="opd_front_desk", **base)

    # 4. Side questions (price/cost, directory/services/hours/floors, or FAQ) even when mid-booking
    if _PRICE_RE.search(lowered) and not any(k in lowered for k in ("confirm", "yes", "book it")):
        return TurnInterpretation(intent="price_inquiry", is_side_question=True, **base)
    if _DIRECTORY_RE.search(lowered) and not any(k in lowered for k in ("book", "reserve", "reschedule", "cancel", "bed", "appointment")):
        return TurnInterpretation(intent="directory_inquiry", is_side_question=True, **base)
    if _FAQ_RE.search(lowered) and not any(k in lowered for k in ("book", "reschedule", "appointment", "bed")):
        return TurnInterpretation(intent="faq", is_side_question=True, **base)

    # 5. Recap / recovery
    if any(k in lowered for k in ("what is booked", "recap", "already confirmed", "my status", "meri booking", "continue", "recover")):
        return TurnInterpretation(intent="recap", **base)

    # 6. Pending confirmation or explicit slot modification ("Actually, Saturday. Same doctor.")
    has_mod_cue = bool(
        re.search(r"\b(actually|instead|wait|change|nahi|balak|shift)\b", lowered)
        or keep_doc
        or weekday
        or time_window
        or preferred_hour
        or doctor_name
    )
    if pend and not pend.get("confirmed") and pend.get("token"):
        if has_mod_cue and (weekday or time_window or preferred_hour or doctor_name or keep_doc or "change" in lowered or "instead" in lowered or "actually" in lowered):
            active_intent = "reschedule_appointment" if col.get("intent") == "reschedule" else "book_appointment"
            return TurnInterpretation(
                intent=active_intent,
                correction_type="change_slot",
                has_slot_modification=True,
                **base,
            )
        if _YES_RE.search(lowered):
            return TurnInterpretation(intent="confirm_yes", **base)
        if _NO_RE.search(lowered):
            return TurnInterpretation(intent="confirm_no", **base)

    # 6b. Greeting / acknowledgement when no slot confirmation is active
    if _GREETING_RE.search(lowered):
        return TurnInterpretation(intent="greeting", **base)

    # 6c. Confirmation "Yes / Book it" right after a slot or bed option was offered
    if (col.get("selected_slot_id") or col.get("intent") in {"book", "reschedule", "bed"}) and _YES_RE.search(lowered):
        return TurnInterpretation(intent="confirm_yes", **base)

    # 7. Reschedule paraphrases ("I already have an appointment. Can you move it?")
    if _RESCHEDULE_RE.search(lowered):
        return TurnInterpretation(intent="reschedule_appointment", **base)

    # 8. Explicit cancel (affirmative, non-negated)
    if re.search(r"\b(cancel|radd)\b", lowered) and any(k in lowered for k in ("appointment", "booking", "slot", "my", "meri", "kar")):
        return TurnInterpretation(intent="cancel_appointment", **base)

    # 9. Bed inquiry vs bed booking
    if "bed" in lowered or "admit" in lowered or "admission" in lowered or ward_type:
        wants_book = any(k in lowered for k in ("book", "reserve", "hold", "admit", "chahiye")) and not any(
            k in lowered for k in ("anything available", "is anything", "available", "status", "khali")
        )
        return TurnInterpretation(intent="bed_book" if wants_book else "bed_inquiry", **base)

    # 10. Booking / slot inquiry (explicit or continuation with new date/doctor/time)
    if any(
        k in lowered
        for k in ("book", "appointment", "slot", "doctor", "dr.", "schedule", "check", "available", "chahiye")
    ) or doctor_name or department or weekday or time_window or preferred_hour:
        target_intent: IntentName = "reschedule_appointment" if col.get("intent") == "reschedule" else "book_appointment"
        return TurnInterpretation(
            intent=target_intent,
            has_slot_modification=bool(
                col.get("intent") in {"book", "reschedule"}
                and (weekday or time_window or doctor_name or keep_doc or "actually" in lowered)
            ),
            **base,
        )

    # 11. Providing verification details (phone / DOB / full name) while in an active flow
    if phone or dob or full_name:
        return TurnInterpretation(intent="provide_details", **base)

    # 12. Fallback FAQ if hospital question words appear
    if any(k in lowered for k in ("hospital", "hours", "timing", "visit", "rule", "policy", "kahan")):
        return TurnInterpretation(intent="faq", is_side_question=True, **base)

    return TurnInterpretation(intent="unclear", **base)


class TurnInterpreter:
    """Interprets caller turns via LLM JSON mode when keyed, or semantic NLU offline."""

    def __init__(self) -> None:
        self._groq_key = os.getenv("GROQ_API_KEY", "").strip()
        self._openai_key = os.getenv("OPENAI_API_KEY", "").strip()
        self._gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        import sys

        if (os.getenv("PYTEST_CURRENT_TEST") or "pytest" in sys.modules) and not os.getenv("VANI_ALLOW_LIVE_IN_TESTS"):
            self._use_mock = True
        else:
            self._use_mock = os.getenv("USE_MOCK_PROVIDERS", "true").strip().lower() in {"1", "true", "yes", "on"}

    async def interpret(
        self,
        text: str,
        *,
        lang_hint: str,
        collected: dict[str, Any],
        pending_action: dict[str, Any],
        recent_turns: list[dict[str, str]],
    ) -> TurnInterpretation:
        """Return structured TurnInterpretation using live LLM (if enabled+keyed) else semantic NLU."""
        if not self._use_mock and (self._groq_key or self._openai_key or self._gemini_key):
            llm_res = await self._try_llm_interpret(
                text,
                lang_hint=lang_hint,
                collected=collected,
                pending_action=pending_action,
                recent_turns=recent_turns,
            )
            if llm_res is not None:
                return llm_res

        return parse_turn_semantic(
            text,
            lang_hint=lang_hint,
            collected=collected,
            pending_action=pending_action,
            recent_turns=recent_turns,
        )

    async def _try_llm_interpret(
        self,
        text: str,
        *,
        lang_hint: str,
        collected: dict[str, Any],
        pending_action: dict[str, Any],
        recent_turns: list[dict[str, str]],
    ) -> TurnInterpretation | None:
        if self._groq_key:
            url = "https://api.groq.com/openai/v1/chat/completions"
            key = self._groq_key
            model = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")
        elif self._openai_key:
            url = "https://api.openai.com/v1/chat/completions"
            key = self._openai_key
            model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        else:
            url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
            key = self._gemini_key
            model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

        sys_prompt = (
            "You are Vani, the AI hospital frontdesk receptionist for CarePlus Hospital. "
            "Assess what the caller is asking and output ONLY valid JSON with keys: "
            "intent (greeting|book_appointment|reschedule_appointment|cancel_appointment|bed_inquiry|bed_book|price_inquiry|directory_inquiry|faq|billing_handoff|diagnostics_handoff|opd_handoff|on_call_handoff|human_handoff|correction|negated_action|confirm_yes|confirm_no|recap|provide_details|unclear), "
            "doctor_name (sharma|mehta|patel|verma|rao|null), department (Cardiology|General Medicine|Pediatrics|Orthopedics|null), "
            "weekday (monday..sunday|today|tomorrow|null), time_window (morning|afternoon|evening|null), preferred_hour (24h string|null), "
            "ward_type (general|semi_private|private|icu|null), patient_relation (self|third_party), keep_existing_doctor (bool), "
            "is_side_question (bool), negated_action (cancel|book|null), correction_type (misheard|change_slot|null), "
            "clarify_prompt (short string|null), suggested_reply (concise 1-2 sentence non-medical reply ONLY for greeting/unclear/general conversational turns; never invent slots, confirmations, or clinical advice). "
            "Hospital context: Doctors Dr. Sharma (Cardiology 2F INR 800), Dr. Mehta (Cardiology 2F INR 850 Mon-Sat), Dr. Patel (General 1F INR 600), Dr. Verma (Pediatrics 1F INR 700), Dr. Rao (Orthopedics 3F INR 900). "
            "OPD Mon-Sat 8AM-9PM closed Sunday; Lunch 1-2PM; Visiting 4-6PM; Emergency 24h; Labs: Blood test INR 300, X-ray 500, ECG 400, Ultrasound 1200, MRI 5000, CT 3500, Ambulance 1000."
        )
        ctx = {
            "collected_safe": {k: v for k, v in collected.items() if k not in {"phone", "dob"}},
            "pending_summary": pending_action.get("summary") if pending_action else None,
            "recent_turns": recent_turns[-4:],
            "utterance": text,
            "lang_hint": lang_hint,
        }
        try:
            async with httpx.AsyncClient(timeout=2.5) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={
                        "model": model,
                        "temperature": 0,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": sys_prompt},
                            {"role": "user", "content": json.dumps(ctx)},
                        ],
                    },
                )
                resp.raise_for_status()
                raw = resp.json()["choices"][0]["message"]["content"]
                data = json.loads(raw)
                fallback = parse_turn_semantic(
                    text,
                    lang_hint=lang_hint,
                    collected=collected,
                    pending_action=pending_action,
                    recent_turns=recent_turns,
                )
                llm_intent = str(data.get("intent") or "")
                chosen_intent = llm_intent if llm_intent in set(IntentName.__args__) else fallback.intent  # type: ignore[attr-defined]
                return TurnInterpretation(
                    intent=chosen_intent,  # type: ignore[arg-type]
                    lang_mix=fallback.lang_mix,
                    doctor_name=data.get("doctor_name") or fallback.doctor_name,
                    department=data.get("department") or fallback.department,
                    weekday=data.get("weekday") or fallback.weekday,
                    time_window=data.get("time_window") or fallback.time_window,
                    preferred_hour=data.get("preferred_hour") or fallback.preferred_hour,
                    ward_type=data.get("ward_type") or fallback.ward_type,
                    phone=fallback.phone,
                    dob=fallback.dob,
                    full_name=fallback.full_name,
                    patient_relation=data.get("patient_relation") or fallback.patient_relation,
                    department_queue=fallback.department_queue,
                    keep_existing_doctor=bool(data.get("keep_existing_doctor", fallback.keep_existing_doctor)),
                    is_side_question=bool(data.get("is_side_question", fallback.is_side_question)),
                    has_slot_modification=fallback.has_slot_modification,
                    negated_action=data.get("negated_action") or fallback.negated_action,
                    correction_type=data.get("correction_type") or fallback.correction_type,
                    clarify_prompt=data.get("clarify_prompt"),
                    suggested_reply=data.get("suggested_reply"),
                    source="llm_json",
                )
        except Exception:
            return None
