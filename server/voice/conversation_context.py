"""Bounded, expiring session context; factual replies stay in database handlers."""
import re
import json
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from collections import OrderedDict

_sessions = OrderedDict()
_lock = threading.Lock()
_private_steps = {'name', 'age', 'mobile', 'otp', 'email', 'email-confirm',
                  'lookup-otp', 'lookup-email', 'checkout', 'confirm'}
_turn_cache = ContextVar('vani_turn_cache', default=None)


@contextmanager
def turn_scope():
    token = _turn_cache.set({})
    try:
        yield
    finally:
        _turn_cache.reset(token)


def reports_symptom(text):
    """Recognize common symptom reports locally; this makes no diagnosis."""
    value=re.sub(r'[,;.!?।]+',' ',text.casefold())
    if re.search(r'\b(fees?|costs?|prices?|charges?|policy|hours?|timings?)\b|शुल्क|कीमत|समय|नियम|ದರ|ಶುಲ್ಕ',value):
        return False
    for clause in re.split(r'\b(?:but|and|lekin|aur)\b|लेकिन|और|ಆದರೆ',value):
        if re.search(r'(?:^|\s)(?:no|not|without|nahi|nahin|नहीं|नही|मत)(?:\s|$)|ನೋವಿಲ್ಲ|ಇಲ್ಲ',clause):
            continue
        if re.search(r'\b(?:pain|aches?|hurts?|fever|cough|vomiting|injur(?:y|ed)|dard|bukhar|khansi|ulti)\b|दर्द|बुखार|खाँसी|खांसी|उल्टी|चोट|ನೋವು|ಜ್ವರ|ಕೆಮ್ಮು|ವಾಂತಿ',clause):
            return True
    return False


def history(sid):
    with _lock:
        entry = _sessions.get(sid)
        if not entry or entry[0] < time.monotonic():
            _sessions.pop(sid, None)
            return ''
        return '\n'.join(entry[1])


def remember(sid, question, result, *, previous_step=''):
    if not sid:
        return
    # Never retain verification, payment, identity or booking form exchanges.
    if (previous_step in _private_steps or result.get('step') in _private_steps
            or result.get('booking') or result.get('otp')):
        return
    text = f'Patient: {question}\nAssistant: {result.get("reply", "")}'
    if re.search(r'\d{6,}|\S+@\S+', text):
        return
    with _lock:
        entry = _sessions.get(sid)
        turns = list(entry[1]) if entry and entry[0] > time.monotonic() else []
        turns.append(text[:800])
        _sessions[sid] = (time.monotonic() + 1800, turns[-6:])
        _sessions.move_to_end(sid)
        while len(_sessions) > 2048:
            _sessions.popitem(last=False)


def interpret(sid, question, draft):
    cache = _turn_cache.get()
    key = (sid, question, str(draft))
    if cache is None:
        return _interpret(sid, question, draft)
    if key not in cache:
        cache[key] = _interpret(sid, question, draft)
    return cache[key]


def _interpret(sid, question, draft):
    import gemini_router
    if not gemini_router.configured():
        return None
    try:
        state = json.loads(draft[0]) if draft else {}
    except (ValueError, TypeError, IndexError):
        return None
    if not isinstance(state, dict):
        return None
    if state.get('step') in _private_steps:
        return None
    # Only operational fields are eligible: never serialize the whole draft.
    safe = {key: state[key] for key in (
        'service', 'kind', 'arrival_date', 'preferred_day', 'days',
        'start', 'offer', 'arrival', 'departure',
    ) if isinstance(state.get(key), (str, int, float))}
    if state.get('service') in ('Doctor', 'Lab') and isinstance(state.get('resource'), str):
        safe['resource'] = state['resource']
    recent = history(sid)
    if safe:
        recent += '\nCurrent booking selections (context only): ' + json.dumps(safe)
    return gemini_router.route_intent(question, history=recent,
                                     step=state.get('step', ''),
                                     service=state.get('service', ''),
                                     prompt=state.get('prompt', ''))
