"""Zero-latency live sentiment & escalation radar for active calls.

Scores caller friction per turn using deterministic signals (no extra LLM call):
- EN / HI / Hinglish frustration keywords
- Repeated consecutive fallback / misrecognition replies
- Repeated identical caller phrases
- High turn count with no completed booking or handoff
- Instant RED on safety / emergency triggers
"""
import re
import threading
from collections import deque

_LOCK = threading.Lock()
_STATE: dict[str, dict] = {}
_MAX_SESSIONS = 512

_FRUSTRATION_RE = re.compile(
    r'\b(angry|frustrated|annoyed|useless|terrible|worst|stupid|ridiculous|pathetic|'
    r'not working|waste of time|complaint|complain|horrible|bad service|irritat\w*|'
    r'gussa|bakwas|bekar|nahi samajh|pareshan|dimag kharab|kya bakwas|faltu)\b|'
    r'गुस्सा|बकवास|बेकार|परेशान|बार-बार|समझ नहीं',
    re.I,
)

_FALLBACK_PREFIXES = (
    'I could not find',
    'I can help with hospital',
    "I didn't catch",
    'I didn’t catch',
    'Please repeat',
    'Please give a valid',
    'Please provide an age',
    'Invalid number',
    'Invalid code',
    'Sorry, I missed that',
)


def _ensure(prefix: str) -> dict:
    if prefix not in _STATE:
        if len(_STATE) >= _MAX_SESSIONS:
            oldest = next(iter(_STATE))
            _STATE.pop(oldest, None)
        _STATE[prefix] = {
            'turns': 0,
            'fallback_streak': 0,
            'frustration_hits': 0,
            'last_inputs': deque(maxlen=4),
            'safety': False,
            'resolved': False,
            'score': 0,
            'level': 'normal',
            'reasons': [],
        }
    return _STATE[prefix]


def observe(session_prefix: str, caller_text: str, result: dict) -> dict:
    """Update rolling escalation score for a call turn and return radar snapshot."""
    if not session_prefix:
        return {'level': 'normal', 'score': 0, 'reasons': []}
    text = (caller_text or '').strip()
    reply = str((result or {}).get('reply') or '')
    with _LOCK:
        st = _ensure(session_prefix)
        st['turns'] += 1
        if result.get('booking') or result.get('paidReference') or result.get('receptionReference'):
            st['resolved'] = True
        if result.get('safety'):
            st['safety'] = True

        if text and _FRUSTRATION_RE.search(text):
            st['frustration_hits'] += 1

        if any(reply.startswith(p) for p in _FALLBACK_PREFIXES):
            st['fallback_streak'] += 1
        else:
            st['fallback_streak'] = 0

        norm = ' '.join(text.lower().split())
        if len(norm) >= 4:
            st['last_inputs'].append(norm)
        repeats = sum(1 for x in st['last_inputs'] if x == norm) if len(norm) >= 4 else 0

        score = 0
        reasons: list[str] = []
        if st['safety']:
            score += 5
            reasons.append('Safety / emergency trigger')
        if st['frustration_hits'] > 0:
            score += min(4, st['frustration_hits'] * 2)
            reasons.append(f"Frustration cues ({st['frustration_hits']}×)")
        if st['fallback_streak'] >= 2:
            score += min(4, st['fallback_streak'] * 2)
            reasons.append(f"Repeated fallback ({st['fallback_streak']}×)")
        elif st['fallback_streak'] == 1:
            score += 1
        if repeats >= 2:
            score += 2
            reasons.append(f'Caller repeated phrase ({repeats}×)')
        if st['turns'] >= 8 and not st['resolved']:
            score += 1
            reasons.append('Long call without booking')

        level = 'red' if (st['safety'] or score >= 4) else ('amber' if score >= 2 else 'normal')
        st['score'] = score
        st['level'] = level
        st['reasons'] = reasons
        return {'level': level, 'score': score, 'reasons': list(reasons)}


def snapshot(session_prefix: str) -> dict:
    with _LOCK:
        st = _STATE.get(session_prefix)
        if not st:
            return {'level': 'normal', 'score': 0, 'reasons': []}
        return {'level': st['level'], 'score': st['score'], 'reasons': list(st['reasons'])}


def clear(session_prefix: str) -> None:
    with _LOCK:
        _STATE.pop(session_prefix, None)
