"""Staff Whisper / Copilot queue for steering live Vani calls seamlessly.

- Instructions are single-use, TTL-scoped (120s), and max 180 characters.
- Raw phone numbers and 6-digit OTPs are masked before storage.
- Never exposes internal 'staff whisper' labels to the caller.
- Auto-translates into Hindi/Hinglish when caller switched language mid-call
  and Gemini is available; gracefully falls back to original text otherwise.
"""
import re
import threading
import time
import requests

_LOCK = threading.Lock()
_QUEUE: dict[str, dict] = {}
_TTL_S = 120
_SENSITIVE_RE = re.compile(r'\b[6-9]\d{9}\b|\b\d{6}\b')


def _clean(text: str) -> str:
    t = ' '.join(str(text or '').replace('\r', ' ').replace('\n', ' ').split())
    t = _SENSITIVE_RE.sub('[redacted]', t)
    return t[:180].strip()


def push(session_prefix: str, note: str, mode: str = 'prepend') -> dict:
    cleaned = _clean(note)
    if not session_prefix or not re.fullmatch(r'[A-Za-z0-9]{4,16}', session_prefix):
        raise ValueError('Invalid session id.')
    if not cleaned:
        raise ValueError('Enter a short instruction for Vani.')
    safe_mode = 'replace' if mode == 'replace' else 'prepend'
    entry = {
        'note': cleaned,
        'mode': safe_mode,
        'at': int(time.time()),
        'expires': time.monotonic() + _TTL_S,
        'delivered': False,
    }
    with _LOCK:
        _QUEUE[session_prefix] = entry
    return {'queued': True, 'session': session_prefix, 'mode': safe_mode, 'note': cleaned}


def peek(session_prefix: str) -> dict | None:
    with _LOCK:
        entry = _QUEUE.get(session_prefix)
        if not entry or entry['expires'] <= time.monotonic():
            _QUEUE.pop(session_prefix, None)
            return None
        return {'note': entry['note'], 'mode': entry['mode'], 'at': entry['at']}


def pop(session_prefix: str) -> dict | None:
    with _LOCK:
        entry = _QUEUE.pop(session_prefix, None)
    if not entry or entry['expires'] <= time.monotonic():
        return None
    return entry


def localize(note: str, lang: str) -> str:
    """Translate staff whisper into Hindi/Hinglish if caller switched mid-call."""
    if lang not in ('hi', 'hinglish'):
        return note
    import os
    key = os.getenv('GEMINI_API_KEY', '').strip()
    if not key:
        return note
    target = 'polite spoken Hindi in Devanagari' if lang == 'hi' else 'natural polite Hinglish in Roman script'
    model = os.getenv('GEMINI_MODEL', 'gemini-flash-latest').strip() or 'gemini-flash-latest'
    try:
        resp = requests.post(
            f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent',
            params={'key': key},
            json={
                'contents': [{'role': 'user', 'parts': [{'text': f'Rewrite this short hospital receptionist message naturally in {target}. Return ONLY the translated sentence, nothing else: {note}'}]}],
                'generationConfig': {'temperature': 0.1, 'maxOutputTokens': 120},
            },
            timeout=2.5,
        )
        if resp.status_code == 200:
            out = resp.json()['candidates'][0]['content']['parts'][0]['text'].strip()
            if out and len(out) <= 260:
                return out
    except Exception:
        pass
    return note


def apply_to_reply(session_prefix: str, result: dict, lang: str) -> dict | None:
    """If a staff whisper is queued for this session, weave it into result['reply']."""
    entry = pop(session_prefix)
    if not entry or not isinstance(result, dict):
        return None
    spoken = localize(entry['note'], lang)
    base = str(result.get('reply') or '').strip()
    if entry['mode'] == 'replace' or not base:
        result['reply'] = spoken
    else:
        result['reply'] = f'{spoken} {base}'
    result['whisperApplied'] = True
    return {'note': entry['note'], 'spoken': spoken, 'mode': entry['mode']}
