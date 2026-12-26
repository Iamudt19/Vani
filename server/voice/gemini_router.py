"""Context-aware Gemini 2.5 Flash intent & natural-answer normalizer.

Makes Vani conversational instead of scripted while keeping 100% deterministic
database truth and zero hallucination:
- Receives only safe conversational state (step, service, last prompt) — NEVER
  raw OTP codes, phone numbers, or emails.
- Returns strict JSON describing whether the caller is answering the current
  step, asking a side question, changing their booking, or reporting an emergency.
- Never invents prices, slots, booking IDs, or medical advice.
"""
import json
import os
import re
import requests

DEFAULT_MODEL = 'gemini-2.5-flash'
_SENSITIVE_RE = re.compile(r'\b\d{6}\b|\b\d{10}\b')

_SYSTEM_PROMPT = (
    'You are the natural-language understanding layer for CarePlus Hospital (Patna, India) AI frontdesk. '
    'Understand what the caller actually means given the current step and last question — do NOT require scripted keywords. '
    'Output ONLY strict JSON:\n'
    '{\n'
    '  "action": "answer_step|side_question|new_intent|confirm|cancel|emergency",\n'
    '  "intent": "info|book|reschedule|cancel|lookup|payment|staff|emergency|unknown",\n'
    '  "normalized_query": "concise clean English value or question for the hospital system",\n'
    '  "service": "Bed|Doctor|Lab|Ambulance|General|null",\n'
    '  "lang": "en|hi|hinglish"\n'
    '}\n'
    'Rules:\n'
    '- If step="type" and user says "regular one is fine" -> {"action":"answer_step","intent":"book","normalized_query":"general","service":"Bed","lang":"en"}.\n'
    '- If step="age" and user says "he just turned twenty five" -> {"action":"answer_step","intent":"book","normalized_query":"25","service":"Bed","lang":"en"}.\n'
    '- If step="arrival" and user says "I will come tomorrow morning around 10" -> {"action":"answer_step","intent":"book","normalized_query":"tomorrow at 10 AM","service":"Bed","lang":"en"}.\n'
    '- If step="days" and user says "just for a couple of nights" -> {"action":"answer_step","intent":"book","normalized_query":"2 days","service":"Bed","lang":"en"}.\n'
    '- If user asks a side question mid-booking (e.g. "wait how much is ICU?" or "is pharmacy open?") -> action="side_question", normalized_query="clean question".\n'
    '- If user wants to confirm/proceed ("yes sure", "go ahead", "confirm the email", "haan pakka") -> action="confirm".\n'
    '- If user reports chest pain, breathing trouble, bleeding, stroke, suicide, or urgent emergency -> action="emergency", intent="emergency".\n'
    '- For Hindi/Hinglish (e.g. "bhaiya khun janch ka rate batao") -> translate normalized_query to clean English, keep lang="hi" or "hinglish".\n'
    '- Never invent prices, slots, booking IDs, or medical advice.'
)


def configured() -> bool:
    return bool(os.getenv('GEMINI_API_KEY', '').strip())


_last_status = 'not_called'


def status() -> str:
    return _last_status


def route_intent(
    text: str,
    *,
    step: str = '',
    service: str = '',
    prompt: str = '',
    timeout: float = 2.5,
) -> dict | None:
    """Return context-aware intent JSON or None if unconfigured/unavailable/sensitive."""
    if not configured() or not isinstance(text, str):
        return None
    clean = text.strip()
    if len(clean) < 2 or len(clean) > 350 or '@' in clean or _SENSITIVE_RE.search(clean):
        return None
    if step in ('mobile', 'otp', 'lookup-otp', 'email', 'lookup-email'):
        return None
    key = os.environ['GEMINI_API_KEY'].strip()
    model = os.getenv('GEMINI_MODEL', DEFAULT_MODEL).strip() or DEFAULT_MODEL
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
    context = f'Current step: {step or "idle"}\nCurrent service: {service or "none"}\nLast question asked: {(prompt or "")[:180]}\nCaller said: {clean}'
    body = {
        'system_instruction': {'parts': [{'text': _SYSTEM_PROMPT}]},
        'contents': [{'role': 'user', 'parts': [{'text': context}]}],
        'generationConfig': {
            'temperature': 0.0,
            'maxOutputTokens': 256,
            'responseMimeType': 'application/json',
            'thinkingConfig': {'thinkingBudget': 0},
        },
    }
    global _last_status
    try:
        resp = requests.post(url, params={'key': key}, json=body, timeout=timeout)
        if resp.status_code != 200:
            _last_status = f'http_{resp.status_code}'
            import logging
            logging.warning('Gemini NLU HTTP %s', resp.status_code)
            return None
        raw = resp.json()['candidates'][0]['content']['parts'][0]['text']
        data = json.loads(raw)
        if not isinstance(data, dict):
            _last_status = 'not_dict'
            return None
        nq = str(data.get('normalized_query') or '').strip()
        if not nq or len(nq) > 200:
            _last_status = 'empty_query'
            return None
        _last_status = 'ok'
        return {
            'action': str(data.get('action') or 'new_intent'),
            'intent': str(data.get('intent') or 'unknown'),
            'normalized_query': nq,
            'service': data.get('service'),
            'lang': data.get('lang') if data.get('lang') in ('en', 'hi', 'hinglish') else 'en',
        }
    except Exception as exc:
        _last_status = type(exc).__name__
        return None
