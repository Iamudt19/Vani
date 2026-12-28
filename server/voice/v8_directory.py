"""Use V8 only for wording. Never send transcripts or session IDs."""
import http.client
import json
import os
from pathlib import Path
import re
import threading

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


def live(path, payload):
    host = os.getenv('VANI_V8_HOST', '')
    token = os.getenv('VANI_V8_TOKEN', '')
    if not re.fullmatch(r'[A-Za-z0-9.-]+', host) or len(token) < 32 or not _busy.acquire(False):
        return None
    try:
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
    raw = live('/fee' if fee else '/slots', payload)
    source = 'vani-v8'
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
