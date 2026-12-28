"""Read-only specialty navigation using the configured hospital directory."""
import re
import datetime as dt
import threading
import time
from collections import OrderedDict

import booking
import care
import language
import services

_selected = OrderedDict()
_offers = OrderedDict()
_lock = threading.Lock()


def _offer(sid, phase=None, slot=None):
    if not sid:
        return None
    with _lock:
        if phase == 'clear':
            _offers.pop(sid, None)
            return None
        if phase:
            _offers[sid] = (time.monotonic() + 1800, phase, slot)
            _offers.move_to_end(sid)
            while len(_offers) > 2048:
                _offers.popitem(last=False)
        entry = _offers.get(sid)
        if entry and entry[0] > time.monotonic():
            return entry[1:]
        _offers.pop(sid, None)
        return None


def followup(sid, question, connection, lang='en'):
    """Resolve short replies to the last matching doctors without an NLU call."""
    offer = _offer(sid)
    selected = _selection(sid)
    if not offer:
        return None
    q = language.normalize(question, '').casefold().strip(' .!?')
    if specialty(q) or re.search(r'\b(?:doctor|dr\.?|specialist)\s+\w+', q):
        return None
    yes = q in ('yes', 'yes please', 'yeah', 'yep', 'okay', 'ok', 'sure', 'go ahead', 'mhmm', 'mhm', 'mm-hmm', 'uh-huh', 'हाँ', 'हां')
    details = bool(re.search(r'\b(dates?|fees?|cost|price|timings?|schedule|availability|openings?)\b', q)) or bool(re.fullmatch(r'(?:yes[ ,.]*)?(?:please )?(?:tell me |show me |i (?:would like|want) )?(?:the )?(?:timings?|fees?|both|another time|another slot|a different time|next available)(?: please)?', q))
    another = bool(re.search(r'\b(another|different|next available)\b', q) and re.search(r'\b(time|slot|available)\b', q))
    book = bool(re.fullmatch(r'(?:yes[ ,.]*)?(?:please )?(?:book|reserve|schedule)(?: it| him| her| this| the appointment)?(?: please)?', q))
    phase, last = offer
    requested_day = _requested_day(q)
    if not (yes or details or another or book or requested_day):
        return None
    if phase == 'matches':
        docs = [connection.select('doctors', None, {'id': key}).fetchone() for key in last]
        docs = [doc for doc in docs if doc]
        if book:
            return booking.result('Which doctor would you like to book? ' + ', '.join('Dr ' + doc[1] for doc in docs), topic='doctors')
        if docs:
            return _details(connection, docs, q, lang, sid=sid)
        return None
    doc = connection.select('doctors', None, {'id': selected}).fetchone()
    if not doc:
        _offer(sid, 'clear')
        return None
    if (yes and phase == 'book') or book:
        _offer(sid, 'clear')
        when = services.local(last).strftime('%Y-%m-%d %H:%M') if last and phase == 'book' else ''
        return f'book doctor {doc[1]} {when}'.strip()
    wants_fee = bool(re.search(r'\bfees?\b|\bboth\b', q))
    wants_time = bool(re.search(r'\btimings?\b|\btime\b|\bslot\b|\bavailable\b|\bboth\b', q))
    if wants_fee and not wants_time and not re.search(r'\bdates?\b', q):
        return language.translate(booking.result(
            f'Dr {doc[1]}\u2019s consultation fee is {doc[6]} rupees.', topic='doctors'), lang)
    after = int(care.now().timestamp())
    if another and last:
        after = max(after, last)
    slot = (services.next_slot(connection, dict(service='Doctor', resource=doc[0]), after)
            if another and not requested_day else _opening(connection, doc, q))
    _offer(sid, 'book' if slot else 'details', slot)
    return _details(connection, [doc], q, lang, slot=slot, sid=sid)


def _details(connection, docs, question, lang='en', slot=None, sid=''):
    timing = bool(re.search(r'\b(timings?|time|hours?|schedule)\b|समय', question))
    lines = []
    for doc in docs:
        opening = slot if len(docs) == 1 and slot else _opening(connection, doc, question)
        dates = services.local(opening).strftime('%d %B %Y') if opening else None
        if lang != 'en':
            text = f'Dr {doc[1]} की फीस {doc[6]} रुपये है। '
            text += f'अगली उपलब्ध तारीख {dates} है।' if dates else 'इस अवधि में कोई उपलब्ध अपॉइंटमेंट नहीं मिला।'
            if timing:
                text += f' समय: {care.clock(doc[4])} से {care.clock(doc[5])} IST।'
        else:
            text = f"Dr {doc[1]}'s consultation fee is {doc[6]} rupees. "
            text += f'Next opening is {dates}.' if dates else 'No opening was found in the requested period.'
            if timing:
                text += f' Consultation timings: {care.clock(doc[4])} to {care.clock(doc[5])} IST.'
                if opening:
                    text += f' Next available time: {services.local(opening).strftime("%I:%M %p")} IST.'
        if len(docs) == 1:
            _selection(sid, doc[0])
            _offer(sid, 'book' if opening else 'details', opening)
        if opening:
            text += (f' ???? ?? {dates} ?? ?????????? ??? ???? ???????, ?? ??? ????? ????? ????? ????????'
                     if lang != 'en' else f' Would you like to book an appointment on {dates}, or check a different date?')
        else:
            text += (' ???? ?? ??? ????? ????? ????? ????????' if lang != 'en'
                     else ' Would you like to check a different date?')
        lines.append(text)
    return booking.result(' '.join(lines), topic='doctors')


def _selection(sid, doctor=None, *, clear=False):
    if not sid:
        return None
    with _lock:
        if clear:
            _selected.pop(sid, None)
            return None
        if doctor is not None:
            _selected[sid] = (time.monotonic() + 1800, doctor)
            _selected.move_to_end(sid)
            while len(_selected) > 2048:
                _selected.popitem(last=False)
        entry = _selected.get(sid)
        if entry and entry[0] > time.monotonic():
            return entry[1]
        _selected.pop(sid, None)
        return None


def is_followup(sid, question):
    """Keep direct named appointments in the standard voice flow."""
    return bool(_selection(sid) and re.search(
        r'\b(him|her|them|this doctor|that doctor|same doctor)\b|इसी|उसको|उनको|इन्हीं|उनकी|इनकी',
        question.casefold()))


def booking_query(sid, question, connection):
    """Resolve an explicit named/pronoun booking request into the existing workflow."""
    q = language.normalize(question, '').casefold()
    if not re.search(r'\b(book|reserve|schedule)\b|बुक', q):
        return None
    if re.search(r"\b(no|not|never|dont|don't|cancel|reschedule)\b|नहीं|नही|मत", q):
        return None
    docs = connection.select('doctors', None, order=[('id', 1)]).fetchall()
    named = care.match_doctor(docs, q)
    if not named and re.search(r'\b(it|him|her|them|this doctor|that doctor|same doctor|appointment)\b|इसी|उसको|उनको|इन्हीं|उनकी|इनकी', q):
        selected = _selection(sid)
        named = next((d for d in docs if d[0] == selected), None)
    if not named:
        return None
    # Retain requested date/time and all other user details for validated parsing.
    return 'book doctor ' + named[1] + ' ' + q


def _requested_day(question):
    day = care.date_for(question)
    if day:
        return day
    patterns = ((r'\b\d{4}-\d{2}-\d{2}\b', '%Y-%m-%d'),
                (r'\b\d{1,2} [a-z]+ \d{4}\b', '%d %B %Y'),
                (r'\b\d{1,2} [a-z]+\b', '%d %B'))
    for pattern, fmt in patterns:
        match = re.search(pattern, question.casefold())
        if match:
            try:
                value = match[0]
                if '%Y' not in fmt:
                    value += ' ' + str(care.now().year)
                    fmt += ' %Y'
                return dt.datetime.strptime(value, fmt).date()
            except ValueError:
                continue
    return None


def _opening(connection, doc, q):
    day = _requested_day(q)
    after = int(care.now().timestamp())
    hour = care.hour(q)
    if hour is not None:
        day = day or care.now().date()
        requested = services.epoch(str(day), f'{int(hour):02}:{round(hour % 1 * 60):02}')
        return requested if requested > after and services.available(
            connection, dict(service='Doctor', resource=doc[0]), requested) else None
    if day:
        after = max(after, services.epoch(str(day), '00:00') - 1)
    slot = services.next_slot(connection, dict(service='Doctor', resource=doc[0]), after)
    return slot if slot and (not day or services.local(slot).date() == day) else None


# Match specialty names, never seed-specific doctor IDs.
SPECIALTIES = (
    ('Gastroenterology', r'gastro|stomach|abdom|digest|पेट|पाचन|pe[ṭt]|pet|ಹೊಟ್ಟೆ', r'gastro'),
    ('Cardiology', r'heart|cardio|दिल|हृदय|dil', r'cardio'),
    ('Neurology', r'neuro|brain|migraine|दिमाग|मस्तिष्क|dimag', r'neuro'),
    ('Orthopedics', r'fractur|broken|sprain|ortho|bone|joint|हड्डी|जोड़|haddi|घुटन', r'ortho'),
    ('Dermatology', r'dermato|skin|त्वचा|चर्म|खुजली', r'dermato'),
    ('Ophthalmology', r'ophthal|eye|आंख|आँख', r'ophthal'),
    ('ENT', r'ear|nose|throat|ent|कान|नाक|गला', r'\bent\b|otolaryng'),
    ('Dental', r'dent|tooth|teeth|दांत|दाँत', r'dent'),
    ('Pulmonology', r'pulmo|lung|फेफड़', r'pulmo'),
    ('Nephrology', r'nephro|kidney|गुर्द|किडनी', r'nephro'),
    ('Urology', r'urolog|bladder|मूत्र', r'urolog'),
    ('Gynecology', r'gynaec|gynec|स्त्री|महिला', r'gynaec|gynec'),
    ('Pediatrics', r'pediatric|paediatric|child|बच्च|bachch', r'pediatric|paediatric'),
    ('General Physician', r'physician|general doctor|fever|cough|बुखार|खांसी|खाँसी|bukhar|khansi', r'general physician|general medicine'),
)


def specialty(text):
    value = text.casefold()
    for label, words, directory in SPECIALTIES:
        # Hindi word fragments need Unicode matching without ASCII word boundaries.
        patterns = words.split('|')
        if any(re.search(r'\b' + p + r'\w*\b', value) if p.isascii()
               else re.search(p, value) for p in patterns):
            return label, directory
    return None


def answer(question, connection=None, sid=''):
    """Handle directory questions before pain is classified as a symptom report."""
    q = question.casefold()
    doctor = re.search(r'\b(doctors?|specialists?|physician)\b|डॉक्टर|डाक्टर|विशेषज्ञ|ವೈದ್ಯ', q)
    target = specialty(q)
    if not doctor and not target and not re.search(r'\b(which|who|kaun\w*|kis|available)\b|कौन|किस|उपलब्ध|अवेलेबल', q):
        return None
    if not doctor and not target and not re.search(r'\bavailable\b|उपलब्ध|अवेलेबल', q):
        return None
    # Explicit booking instructions must still run through the booking engine.
    if re.search(r'\b(book|reserve|cancel|reschedule)\b|बुक|अपॉइंटमेंट.*(?:कर|चाह)', q):
        return None
    if connection is None:
        with care.connect(readonly=True) as c:
            return answer(question, c, sid)
    docs = connection.select('doctors', None, order=[('id', 1)]).fetchall()
    normalized = language.normalize(question, '').casefold()
    named = next((d for d in docs if re.search(r'\b' + re.escape(d[1].casefold()) + r'\b', normalized)), None)
    if not named and re.search(r'\b(this|that|same) doctor\b|ये डॉक्टर|यह डॉक्टर|वो डॉक्टर|वह डॉक्टर', q):
        selected = _selection(sid)
        named = next((d for d in docs if d[0] == selected), None)
    if not doctor and not target and not named:
        return None
    if named and re.search(r'\b(date|fee|cost|price|timing|time|when|schedule)\w*\b|फीस|शुल्क|समय|कब', q):
        _selection(sid, named[0])
        _offer(sid, 'details')
        return _details(connection, [named], normalized,
                        'hi' if re.search(r'[\u0900-\u097f]', q) else 'en', sid=sid)
    hi = bool(re.search(r'[\u0900-\u097f]|\b(kaun\w*|kis|liye|dard|milne|madad|hai|hain)\b', q))
    if not target and not named:
        if re.search(r'\b(names?|list|who|fees?|cost|price|hours?|timings?)\b|नाम|सूची|फीस|शुल्क', q):
            return None
        count = sum(_opening(connection, d, normalized) is not None for d in docs)
        _selection(sid, clear=True)
        _offer(sid, 'clear')
        text = (f'{count} डॉक्टर अपॉइंटमेंट के लिए उपलब्ध हैं। आपको किस डॉक्टर या किस विशेषज्ञता की ज़रूरत है?'
                if hi else f'{count} doctors are available for appointments. Which doctor or specialty do you need?')
        return booking.result(text, topic='doctors')
    if named and re.search(r'\b(available|availability|free|see|meet)\b|उपलब्ध|अवेलेबल|मिल|खाली', q):
        slot = _opening(connection, named, normalized)
        if slot:
            _selection(sid, named[0])
            _offer(sid, 'book', slot)
        else:
            _selection(sid, clear=True)
        text = ((f'डॉक्टर {named[1]} उपलब्ध हैं। क्या आप अपॉइंटमेंट बुक करना चाहते हैं?' if hi
                 else f'Dr {named[1]} is available. Would you like to book an appointment?') if slot else
                (f'डॉक्टर {named[1]} के लिए इस अवधि में खाली अपॉइंटमेंट नहीं मिला। क्या आप दूसरा डॉक्टर या दिन चाहेंगे?' if hi
                 else f'No appointment opening was found for Dr {named[1]} in the requested period. Would you like another doctor or day?'))
        return booking.result(text, topic='doctors')
    if named:
        _selection(sid, named[0])
        matches = [named]
        label = named[2]
    else:
        label, pattern = target
        matches = [d for d in docs if re.search(pattern, d[2], re.I)]
    if matches:
        if len(matches) > 1:
            _selection(sid, clear=True)
            _offer(sid, 'matches', [doc[0] for doc in matches])
        if re.search(r'\b(dates?|fees?|cost|price|timings?|hours?|schedule)\b', q):
            if len(matches) == 1:
                _selection(sid, matches[0][0])
                _offer(sid, 'details')
            return _details(connection, matches, normalized, 'hi' if hi else 'en', sid=sid)
        if len(matches) == 1:
            _selection(sid, matches[0][0])
            _offer(sid, 'details')
        names = ', '.join(f'Dr {d[1]} ({d[2]})' for d in matches)
        text = (f'{label} के लिए हमारी डॉक्टर सूची में {names} हैं। क्या आप अगली उपलब्ध तारीख और फीस जानना चाहते हैं?'
                if hi else f'For your concern, the available doctor options are {names}. Would you like the next available dates and consultation fees?')
    else:
        general = [d for d in docs if re.search(r'general physician|general medicine', d[2], re.I)]
        text = (f'हमारी डॉक्टर सूची में {label} विशेषज्ञ उपलब्ध नहीं है।' if hi
                else f'No {label} specialist is listed in our hospital directory.')
        if general:
            names = ', '.join(f'Dr {d[1]} ({d[2]})' for d in general)
            text += (f' शुरुआती परामर्श के लिए {names} सूची में हैं; रिसेप्शन सही विभाग तक पहुँचने में मदद कर सकता है।'
                     if hi else f' For an initial consultation, the directory lists {names}; reception can help arrange the appropriate department.')
        else:
            text += ' कृपया रिसेप्शन से संपर्क करें।' if hi else ' Please contact reception for help finding the appropriate department.'
    return booking.result(text, topic='doctors')
