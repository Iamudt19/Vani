"""Pre-approved deterministic voice scripts mapped by RedFlagResult.response_key."""

from __future__ import annotations

RESPONSE_SCRIPTS: dict[str, dict[str, str]] = {
    "emergency_medical_108": {
        "en": "I'm connecting you to our staff right now; if this is an emergency please call 108.",
        "hi": "मैं आपको अभी हमारे स्टाफ से जोड़ रही हूँ; यदि यह आपात स्थिति है तो कृपया तुरंत 108 पर कॉल करें।",
        "hi-en": "Main aapko abhi hamare staff se connect kar rahi hoon; agar yeh emergency hai toh please turant 108 par call karein.",
    },
    "emergency_crisis_helpline": {
        "en": "I'm connecting you to our staff right now; if this is an emergency please call 108 or Tele-MANAS at 14416.",
        "hi": "मैं आपको अभी हमारे स्टाफ से जोड़ रही हूँ; यदि यह आपात स्थिति है तो कृपया 108 या टेली-मानस 14416 पर कॉल करें।",
        "hi-en": "Main aapko abhi hamare care staff se connect kar rahi hoon; emergency mein please 108 ya Tele-MANAS 14416 par call karein.",
    },
    "urgent_triage_nurse": {
        "en": "I want to make sure you get proper help right away—let me connect you to our triage nurse now.",
        "hi": "मैं चाहती हूँ कि आपको तुरंत सही मदद मिले—मैं अभी आपको हमारी ट्रायज नर्स से जोड़ रही हूँ।",
        "hi-en": "Main chahti hoon aapko turant sahi help mile—main aapko abhi hamari triage nurse se connect kar rahi hoon.",
    },
    "human_handoff": {
        "en": "Of course—I'm connecting you to a team member right now.",
        "hi": "बिल्कुल—मैं अभी आपको हमारे स्टाफ से जोड़ रही हूँ।",
        "hi-en": "Bilkul—main aapko abhi hamare team member se connect kar rahi hoon.",
    },
    "none": {
        "en": "",
        "hi": "",
        "hi-en": "",
    },
}


def get_safety_response_text(response_key: str, lang: str = "en") -> str:
    """Return the pre-approved fixed voice script for a response_key and language."""
    bucket = RESPONSE_SCRIPTS.get(response_key, RESPONSE_SCRIPTS["none"])
    normalized_lang = (lang or "en").lower()
    if normalized_lang in bucket:
        return bucket[normalized_lang]
    if normalized_lang.startswith("hi"):
        return bucket.get("hi-en", bucket["en"])
    return bucket["en"]
