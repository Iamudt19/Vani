"""Bounded, expiring session context; factual replies stay in database handlers."""
import re
import json
import threading
import time
from collections import OrderedDict

_sessions = OrderedDict()
_lock = threading.Lock()
_private_steps = {'name', 'age', 'mobile', 'otp', 'email', 'email-confirm',
                  'lookup-otp', 'lookup-email', 'checkout', 'confirm'}


def history(sid):
    with _lock:
        entry = _sessions.get(sid)
        if not entry or entry[0] < time.monotonic():
            _sessions.pop(sid, None)
            return ''
        return '\n'.join(entry[1])


def remember(sid, question, result):
    if not sid:
        return
    # Never retain verification, payment, identity or booking form exchanges.
    if result.get('step') in _private_steps or result.get('booking') or result.get('otp'):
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
    import gemini_router
    if not gemini_router.configured():
        return None
    state = json.loads(draft[0]) if draft else {}
    if state.get('step') in _private_steps:
        return None
    return gemini_router.route_intent(question, history=history(sid),
                                     step=state.get('step', ''),
                                     service=state.get('service', ''),
                                     prompt=state.get('prompt', ''))
