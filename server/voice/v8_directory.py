"""Use V8 only for wording. Never send transcripts or session IDs."""
from collections import OrderedDict, deque
import http.client
import json
import os
from pathlib import Path
import re
import threading
import time

import booking
import services

try:
    PHRASES = json.loads(Path(__file__).with_name('v8_phrases.json').read_text(encoding='utf8'))
except (OSError, ValueError):
    PHRASES = {}

_busy = threading.Lock()
_names = {'sharma':'Sharma', 'verma':'Verma', 'gupta':'Gupta', 'singh':'Singh', 'kumar':'Kumar',
          'शर्मा':'Sharma', 'वर्मा':'Verma', 'गुप्ता':'Gupta', 'सिंह':'Singh', 'कुमार':'Kumar'}
_doctor = r'(?:doctor|dr\.?|डॉक्टर|डॉ\.?)\s*([\w\u0900-\u097f]+)'
_fee = re.compile(r"(?:(?:what is |what's )?(?:the )?(?:consultation )?fee (?:for|of) " + _doctor +
                  r"|(?:(?:what is |what's )?(?:the )?)" + _doctor +
                  r"(?:'s| की)? (?:consultation )?(?:fee|fees|फीस|फ़ीस)(?: कितनी है)?)")
_when = re.compile(r'(?:when is |is )?' + _doctor +
                   r' (?:available|free|कब (?:मिलेंगे|आएंगे|उपलब्ध हैं))')


def configured():
    host = os.getenv('VANI_V8_HOST', '')
    token = os.getenv('VANI_V8_TOKEN', '')
    return bool(re.fullmatch(r'[A-Za-z0-9.-]+', host) and len(token) >= 32)


def live(path, payload):
    if not configured() or not _busy.acquire(False):
        return None
    try:
        host, token = os.environ['VANI_V8_HOST'], os.environ['VANI_V8_TOKEN']
        # Fail fast while offline. The laptop needs several seconds for generation.
        conn = http.client.HTTPSConnection(host, timeout=2.5)
        try:
            conn.connect()
            conn.sock.settimeout(15)
            conn.request('POST', path, json.dumps(payload), {
                'Content-Type':'application/json', 'Authorization':'Bearer '+token,
                'Cache-Control':'no-store'})
            response = conn.getresponse()
            if response.status == 200:
                data = json.loads(response.read(1024))
                if isinstance(data, dict):
                    return data.get('reply')
        finally:
            conn.close()
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        _busy.release()


class WordingCache:
    """One background GPU request at a time. Never retain a session or a DB handle."""
    def __init__(self):
        self.lock = threading.Lock()
        self.entries = OrderedDict()
        self.pending = set()
        self.jobs = deque()
        self.worker = None

    def lookup(self, path, payload, expected):
        value = payload['fee'] if path == '/fee' else payload['times'][0]
        key = (path, payload['lang'], payload['name'], value)
        with self.lock:
            text, retry = self.entries.get(key, (None, 0))
            if time.monotonic() >= retry and key not in self.pending and len(self.pending) < 8:
                self.pending.add(key)
                self.jobs.append((key, payload, expected))
                if self.worker is None:
                    self.worker = threading.Thread(target=self._refresh, daemon=True, name='v8-wording')
                    try:
                        self.worker.start()
                    except RuntimeError:
                        self.worker = None
                        self.pending.clear()
                        self.jobs.clear()
            return text if text == expected else None

    def _refresh(self):
        while True:
            with self.lock:
                if not self.jobs:
                    self.worker = None
                    return
                key, payload, expected = self.jobs.popleft()
            try:
                ok = live(key[0], payload) == expected
            except Exception:
                # Optional inference failures must never strand pending keys.
                ok = False
            with self.lock:
                self.pending.remove(key)
                previous = self.entries.get(key, (None, 0))[0]
                text = expected if ok else previous
                self.entries[key] = (text, time.monotonic() + (300 if ok else 30))
                self.entries.move_to_end(key)
                while len(self.entries) > 128:
                    self.entries.popitem(last=False)


_wording = WordingCache()


def answer(question, lang, connection, sid, select):
    if lang not in ('en','hi','hinglish'):
        return None
    q = ' '.join(question.casefold().split()).rstrip(' ?!.।')
    fee = _fee.fullmatch(q)
    match = fee or _when.fullmatch(q)
    if not match:
        return None
    name = _names.get(next(value for value in match.groups() if value))
    if not name:
        return None
    docs = connection.select('doctors', None, {'name': name}).fetchall()
    if len(docs) != 1:
        return None
    doc = docs[0]
    hi = lang != 'en'
    code = 'hi' if hi else 'en'
    doctor = 'Dr. '+name
    payload = dict(lang=code, name=doctor)
    if fee:
        value = doc[6]
        if type(value) is not int or not 0 <= value <= 999999:
            return None
        payload['fee'] = value
        expected = (f'{doctor} की फीस {value} रुपये है।' if hi else f'The fee for {doctor} is {value} rupees.')
    else:
        import care
        slot = services.next_slot(connection, dict(service='Doctor', resource=doc[0]), int(care.now().timestamp()))
        if not slot:
            select(sid, clear=True)
            return booking.result(f'{doctor} के लिए कोई खाली समय नहीं मिला।' if hi else
                                  f'No appointment opening was found for {doctor}.', topic='doctors')
        start = services.local(slot)
        value = start.strftime('%H:%M')
        payload['times'] = [value]
        expected = (f'{doctor} के लिए {value} बजे का समय है।' if hi else f'{doctor} is available at {value}.')
    path = '/fee' if fee else '/slots'
    raw = None
    source = 'vani-v8-cached'
    if configured():
        if os.getenv('VANI_V8_MODE') == 'live':
            raw = live(path, payload)
            source = 'vani-v8'
        else:
            raw = _wording.lookup(path, payload, expected)
    if raw != expected:
        raw = PHRASES.get(f'{code}|{name}|{value}')
        source = 'vani-v8-cached'
    meta = {'replyModel':source} if raw == expected else {}
    text = raw if raw == expected else expected
    if not fee:
        text = f'{start.date()} IST. {text}'
        text += ' क्या आप अपॉइंटमेंट बुक करना चाहते हैं?' if hi else ' Would you like to book an appointment?'
    select(sid, doc[0])
    return booking.result(text, topic='doctors', **meta)
