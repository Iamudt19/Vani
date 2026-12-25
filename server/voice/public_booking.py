"""Route public calls through the patient-facing parts of the local workflow."""
import json
import os
import re
from contextlib import nullcontext
from uuid import UUID

import booking
import care
import conversation
import delivery
import desk
import front_call
import language
import payment_email


def owner(session):
    try:
        value = UUID(session)
    except ValueError:
        return None
    if value.version == 4 and str(value) == session:
        return 'web:' + session
    return None


def normalize_bed(text):
    # Correct a common transcription only in a bed reservation phrase.
    return re.sub(r'\b(book|reserve|need|want)\s+((?:(?:one|a|an|the|this|general|private|icu|emergency)\s+)*)bit\b',
                  r'\1 \2bed', text, flags=re.I)


def directory(session, question, lang):
    if lang == 'en':
        return front_call.answer(session, question)
    return care.answer(question, readonly=True)


def answer(session, question, topic, lang):
    sid = owner(session)
    question = normalize_bed(question)
    clean = language.normalize(question, '') if lang != 'en' else question.lower()
    if topic in ('beds','free','used') and re.fullmatch(r'(?:please )?(?:book|reserve)(?: it| this| one)?(?: for me)?[.!?]?', clean.strip()):
        question = clean = 'book a bed'
    if topic == 'beds' and any(clean.strip() in (k.lower(),k.lower()+' bed') for k in booking.KINDS):
        question = clean = 'book a '+clean.strip()+' bed'
    intent = conversation.target(clean)
    if not sid:
        if intent:
            return booking.result('Start a new call to book using a private session.')
        return directory(session, question, lang)

    store = care.connect()
    with (nullcontext(store) if store.is_mongo else store) as c:
        row = c.select('booking_calls', ['state'], {'session': sid}).fetchone()
        payment = not row and c.select('desk_payments', ['1'], {'token': desk.token(sid)}, limit=1).fetchone()
        rates = {}
        if intent == 'Bed' or re.search(r'\b(?:beds?|prices?|rates?|costs?)\b',clean) and (row or 'bed' in clean):
            for kind, rate in c.select('beds', ['type','daily']):
                if rate is not None:
                    rates.setdefault(kind,set()).add(rate)
    state = json.loads(row[0]) if row else {}
    rate_list = ', '.join(f"{kind} {min(rates[kind])}" if len(rates[kind]) == 1 else f"{kind} {min(rates[kind])} to {max(rates[kind])}"
                          for kind in booking.KINDS if kind in rates)
    if rate_list and re.search(r'price|rate|cost|charge|how much', clean) and not any(k.lower() in clean for k in booking.KINDS):
        return booking.result(f'Daily bed rates in rupees are {rate_list}. Which type would you like?',step=state.get('step',''))
    if not state and payment:
        choice = re.sub(r'\b(?:the )?counter\b', 'reception', question, flags=re.I)
        reply = payment_email.route(desk.token(sid), choice, lang, sid) or desk.payment_question(sid, choice, lang)
        if reply:
            return reply
    if intent == 'Manage' and not state:
        return booking.result('For changes to an existing reservation, please contact reception.')
    if not state and intent not in ('Bed', 'Doctor', 'Lab', 'Ambulance'):
        if re.search(r'\bbeds?\b', clean) and not desk.checker.check_sync(question).matched:
            return care.answer(question, topic, readonly=True)
        return directory(session, question, lang)
    if desk.checker.check_sync(question).matched:
        return desk.route(sid, question, lang, payments=False)
    if not delivery.bind(sid, True):
        return booking.result('Mobile verification is unavailable. Please contact reception.')
    if state.get('step') in ('mobile','otp') and not all(os.getenv('TWILIO_' + k) for k in ('ACCOUNT_SID','AUTH_TOKEN','PHONE_NUMBER')):
        return booking.result('SMS verification is unavailable. Please contact reception.', step=state['step'])
    reply = booking.turn(sid, question, topic, lang, public=True)
    if reply.get('step') == 'type' and rate_list:
        reply['reply'] += (f' Daily rates in rupees: {rate_list}.' if lang == 'en' else f' प्रतिदिन का शुल्क रुपये में: {rate_list}।')
    delivery.notify(sid, reply, lang)
    reply.pop('otp', None)
    reply['smsEnabled'] = True
    if reply.get('booking'):
        reply = desk.record(sid, lang, reply)
    return reply
