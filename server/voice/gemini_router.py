"""Fast, zero-hallucination Gemini Flash structured intent & entity router.

Never generates medical advice, prices, slots, or booking IDs. Strictly extracts
a normalized query and structured JSON intent from messy/paraphrased English,
Hindi, or Hinglish caller speech, then hands control back to Vani's
deterministic database and safety engine.
"""
import json
import os
import re
import requests

DEFAULT_MODEL = 'gemini-2.5-flash'
_SENSITIVE_RE = re.compile(r'\b\d{6}\b|\b\d{10}\b')

_SYSTEM_PROMPT = (
    'You are an intent normalizer for CarePlus Hospital (Patna, India) AI frontdesk. '
    'Output ONLY strict JSON with keys: '
    '{"intent": "info|book|reschedule|cancel|lookup|payment|staff|emergency|unknown", '
    '"normalized_query": "short clean English command for the hospital system", '
    '"service": "Bed|Doctor|Lab|Ambulance|General|null", '
    '"doctor_or_specialty": "string|null", '
    '"bed_type": "General|Private|ICU|Emergency|null", '
    '"lang": "en|hi|hinglish"}. '
    'Examples: '
    '"my dad needs a heart checkup tomorrow" -> '
    '{"intent":"book","normalized_query":"book a heart specialist appointment tomorrow","service":"Doctor","doctor_or_specialty":"Cardiologist","bed_type":null,"lang":"en"}. '
    '"bhaiya khun janch ka rate batao" -> '
    '{"intent":"info","normalized_query":"how much is blood test","service":"Lab","doctor_or_specialty":null,"bed_type":null,"lang":"hinglish"}. '
    '"chest pain cannot breathe" -> '
    '{"intent":"emergency","normalized_query":"chest pain emergency","service":"General","doctor_or_specialty":null,"bed_type":null,"lang":"en"}. '
    'Never invent prices, slots, booking IDs, or medical advice.'
)


def configured() -> bool:
    return bool(os.getenv('GEMINI_API_KEY', '').strip())


def route_intent(text: str, *, timeout: float = 2.5) -> dict | None:
    """Return structured intent JSON or None if unconfigured/unavailable/sensitive."""
    if not configured() or not isinstance(text, str):
        return None
    clean = text.strip()
    if len(clean) < 3 or len(clean) > 350 or '@' in clean or _SENSITIVE_RE.search(clean):
        return None
    key = os.environ['GEMINI_API_KEY'].strip()
    model = os.getenv('GEMINI_MODEL', DEFAULT_MODEL).strip() or DEFAULT_MODEL
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
    body = {
        'system_instruction': {'parts': [{'text': _SYSTEM_PROMPT}]},
        'contents': [{'role': 'user', 'parts': [{'text': clean}]}],
        'generationConfig': {
            'temperature': 0.0,
            'maxOutputTokens': 160,
            'responseMimeType': 'application/json',
        },
    }
    try:
        resp = requests.post(url, params={'key': key}, json=body, timeout=timeout)
        if resp.status_code != 200:
            return None
        raw = resp.json()['candidates'][0]['content']['parts'][0]['text']
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        nq = str(data.get('normalized_query') or '').strip()
        if not nq or len(nq) > 200:
            return None
        return {
            'intent': str(data.get('intent') or 'unknown'),
            'normalized_query': nq,
            'service': data.get('service'),
            'doctor_or_specialty': data.get('doctor_or_specialty'),
            'bed_type': data.get('bed_type'),
            'lang': data.get('lang') if data.get('lang') in ('en', 'hi', 'hinglish') else 'en',
        }
    except Exception:
        return None
