"""Email-based booking form workflow with Unique ID (REQ-XXXX) tracking.

Gives callers a choice on every new booking:
- Continue answering details on the voice call, OR
- Receive an email with a pre-filled web form link (/book?token=...) and Unique ID.

Every email includes the Unique ID (REQ-XXXX -> linked to VAN-/A/LAB-/TRIP-XXXX),
payment links are sent strictly to Email, and returning callers can quote their
Unique ID to hear payment confirmation without leaking private details.
"""
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from email.message import EmailMessage

import booking
import care
import checkout
import durable_jobs
import delivery
import labs
import payment_email
import services

FORM_TTL = 1800  # 30 minutes
_VOICE_TTL = 600
_LOCK = threading.Lock()
_VOICE_SESSIONS: dict[str, dict] = {}
_ephemeral_secret = secrets.token_bytes(32)

_REQ_RE = re.compile(r'\b(?:req|r\s*e\s*q)\s*-?\s*((?:\d\s*){4,5})\b', re.I)
_REF_RE = re.compile(r'\b(van|trip|lab|a)\s*-?\s*(\d[\d\s]{0,6})', re.I)
_BOOK_TRIGGER = re.compile(
    r'\b(book|reserve|schedule|arrange|fix|set\s*up|want a|need a|make a|get a|take a)\b.*\b(bed|room|doctor|doctors|appointment|slot|consultation|lab|blood test|cbc|mri|ct scan|x-?ray|ultrasound|ecg|ambulance)\b'
    r'|\bopen\s+(?:an?\s+|the\s+|my\s+)?(?:(?:new|doctor(?:\'s|s)?)\s+)*(?:appointment|slot|consultation|booking)\b',
    re.I,
)


def new_booking_request(text: str) -> bool:
    """Recognize a fresh reservation, including Hindi's service-first word order."""
    q = text.lower().strip(' .!?।')
    if re.search(r"\b(?:schedule (?:of|for)|opening\s+hours?|when\s+(?:is|are|does|do)\b.*\bopen\b|don['\u2019]?t|do not|not|never|reschedule|cancel|already booked|existing booking|booking (?:id|number|status))\b", q):
        return False
    return bool(_BOOK_TRIGGER.search(q) or re.search(
        r'\b(?:bed|room|appointment|doctor|ambulance|lab test|blood test)\s+(?:book|want|reserve|chahiye)\b'
        r'|\b(?:want|need|make|schedule|open|fix|set\s*up|get|take)\s+(?:an?\s+)?(?:new\s+)?(?:appointment|bed|room|doctor|ambulance|lab test)\b'
        r'|\b(?:want|need)\s+to\s+(?:see|visit|consult)\s+(?:a\s+|the\s+)?(?:doctor|specialist)\b'
        r'|\b(?:new|another)\s+(?:appointment|bed|doctor appointment|bed booking)\b', q))


_ID_LOOKUP_TRIGGER = re.compile(
    r'\b(i (?:already )?have a booking|already booked|check (?:my )?booking|check (?:my )?payment|'
    r'i (?:did|made|completed) the payment|paid online|payment status|my booking id|existing booking)\b',
    re.I,
)
_EMAIL_CHOICE_RE = re.compile(r'\b(e-?mail|mail|form|link|send(?:\s+it)?(?:\s+to)?\s+(?:my\s+)?(?:e-?mail|mail)|email\s+form|fill\s+(?:the\s+)?form)\b|ईमेल|फॉर्म|मेल', re.I)
_VOICE_CHOICE_RE = re.compile(r'\b(call|college|voice|here|on\s+(?:this\s+|the\s+)?call|call\s+itself|finish|tell\s+(?:you\s+)?(?:here|details|on)|ask\s+me|right\s+now|speak|abhi|yahi|yahin)\b|कॉल|यहीं|अभी', re.I)
_DETAIL_HINT_RE = re.compile(r'\b(my\s+name|name\s+is|i\s+am|this\s+is|age|years?|yrs?|phone|mobile|number|today|tomorrow|now|day|night|general|private|icu|emergency|morning|evening|afternoon)\b', re.I)
_CANCEL_RE = re.compile(r'^(?:please\s+)?(cancel|stop|never\s*mind|exit|no\s*thanks)$', re.I)


def _secret() -> bytes:
    val = os.getenv('VANI_SESSION_SECRET', '').strip()
    return val.encode('utf-8') if val else _ephemeral_secret


def base_origin() -> str:
    return os.getenv('VANI_ALLOWED_ORIGINS', 'https://vani-sepia-five.vercel.app').split(',')[0].strip().rstrip('/')


def mask_email(addr: str) -> str:
    if not addr or '@' not in addr:
        return ''
    local, domain = addr.split('@', 1)
    return (local[0] + '***@' + domain) if len(local) <= 2 else (local[0] + '***' + local[-1] + '@' + domain)


def speak_id(ref: str) -> str:
    """Format ID cleanly for TTS (e.g. 'REQ-8421' -> 'R E Q 8 4 2 1')."""
    return ' '.join(ch for ch in str(ref or '').upper() if ch.isalnum())


def extract_id(text: str) -> str | None:
    if not text:
        return None
    m_req = _REQ_RE.search(text)
    if m_req:
        return f'REQ-{re.sub(r"\s+", "", m_req[1])}'
    digits_norm = re.sub(r'\b(?:oh|zero|one|two|three|four|five|six|seven|eight|nine)\b',
                         lambda m: str({'oh':0,'zero':0,'one':1,'two':2,'three':3,'four':4,
                                        'five':5,'six':6,'seven':7,'eight':8,'nine':9}[m[0].lower()]),
                         text, flags=re.I)
    m_req = _REQ_RE.search(digits_norm)
    if m_req:
        return f'REQ-{re.sub(r"\s+", "", m_req[1])}'
    m_ref = _REF_RE.search(digits_norm)
    if m_ref:
        prefix = m_ref[1].upper()
        num = re.sub(r'\s+', '', m_ref[2])
        if prefix == 'A':
            return 'A' + num.zfill(2)
        return f'{prefix}-{num}'
    return None


def issue_token(req_id: str, expires_at: int) -> str:
    raw = f'{req_id}:{int(expires_at)}'.encode('ascii')
    b64 = base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')
    sig = hmac.new(_secret(), raw, hashlib.sha256).hexdigest()[:20]
    return f'{b64}.{sig}'


def verify_token(token: str) -> str | None:
    if not isinstance(token, str) or '.' not in token or len(token) > 120:
        return None
    b64, sig = token.rsplit('.', 1)
    if not re.fullmatch(r'[A-Za-z0-9_-]+', b64) or not re.fullmatch(r'[a-f0-9]{20}', sig):
        return None
    padded = b64 + '=' * (-len(b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode('ascii'))
        req_id, exp_s = raw.decode('ascii').rsplit(':', 1)
        exp = int(exp_s)
    except Exception:
        return None
    expected = hmac.new(_secret(), raw, hashlib.sha256).hexdigest()[:20]
    if not hmac.compare_digest(sig, expected) or exp < int(time.time()):
        return None
    return req_id if re.fullmatch(r'REQ-\d{4,5}', req_id) else None


def _sweep(now: float) -> None:
    for key in [k for k, v in _VOICE_SESSIONS.items() if v.get('expires', 0) <= now]:
        _VOICE_SESSIONS.pop(key, None)


def clear(sid: str) -> None:
    with _LOCK:
        _VOICE_SESSIONS.pop(sid, None)


def is_active(sid: str) -> bool:
    with _LOCK:
        _sweep(time.monotonic())
        return sid in _VOICE_SESSIONS


_LAST_REQ: dict[str, str] = {}


def _detect_service_and_prefill(question: str, sid: str | None = None) -> tuple[str, dict]:
    import symptom_match
    q = question.lower()
    prefill: dict = {}
    slots = booking._extract_bed_slots(q)
    if slots.get('name'):
        prefill['name'] = slots['name']
    if slots.get('age') is not None:
        prefill['age'] = slots['age']
    if slots.get('mobile'):
        prefill['mobile'] = slots['mobile']
    if re.search(r'\b(ambulance|pickup|ride)\b', q):
        return 'Ambulance', prefill
    if re.search(r'\b(blood test|blood sugar|cbc|thyroid|mri|ct scan|x-?ray|ultrasound|ecg|lab)\b', q):
        test = labs.identify(q)
        if test:
            prefill['test'] = test
        return 'Lab', prefill
    if re.search(r'\b(doctor|doctors|appointment|slot|consultation|opd|physician|cardiolog|neurolog|pediatric|ortho)\b', q):
        with care.connect(readonly=True) as c:
            doctor = services.identify(c, q)
            if doctor:
                prefill['doctor'] = doctor[0]
                prefill['doctor_name'] = doctor[1]
            elif sid:
                ctx = symptom_match.get_context(sid)
                if ctx.get('doctor_id'):
                    prefill['doctor'] = ctx['doctor_id']
                    prefill['doctor_name'] = ctx.get('doctor_name')
                    prefill['symptom_label'] = ctx.get('symptom_label')
        day = care.date_for(q)
        if day:
            prefill['preferred_day'] = str(day)
        h = care.hour(q)
        if h is not None:
            prefill['preferred_hour'] = h
        if slots.get('arrival'):
            prefill['arrival'] = dt.datetime.fromtimestamp(slots['arrival'], care.now().tzinfo).strftime('%Y-%m-%dT%H:%M')
        return 'Doctor', prefill
    if slots.get('kind'):
        prefill['kind'] = slots['kind']
    if slots.get('arrival'):
        prefill['arrival'] = dt.datetime.fromtimestamp(slots['arrival'], care.now().tzinfo).strftime('%Y-%m-%dT%H:%M')
    if slots.get('days'):
        prefill['days'] = slots['days']
    return 'Bed', prefill


def _prefill_summary(service: str, prefill: dict) -> str:
    bits = []
    if prefill.get('name'):
        bits.append(prefill['name'])
    if prefill.get('age') is not None:
        bits.append(f"age {prefill['age']}")
    if prefill.get('kind'):
        bits.append(f"{prefill['kind']} bed")
    elif prefill.get('test'):
        bits.append(prefill['test'])
    else:
        bits.append(service)
    if prefill.get('days'):
        bits.append(f"{prefill['days']} day{'s' if prefill['days']!=1 else ''}")
    if prefill.get('arrival'):
        bits.append(prefill['arrival'].replace('T', ' '))
    if prefill.get('mobile'):
        bits.append(f"mobile ending {prefill['mobile'][-4:]}")
    return ', '.join(bits)


def _new_req_id(c) -> str:
    for _ in range(10):
        candidate = f'REQ-{1000 + secrets.randbelow(9000)}'
        if not c.select('booking_forms', ['1'], {'id': candidate}, limit=1).fetchone():
            return candidate
    return f'REQ-{10000 + secrets.randbelow(90000)}'


_EMAIL_MARKER_RE = re.compile(
    r'\b(?:my\s+)?(?:e-?mail|gmail|mail)(?:\s+(?:id|address))?\s+(?:is|:)?\s*(.+)',
    re.I,
)


def _extract_inline_email(text: str) -> str | None:
    """Extract an email address embedded inside a longer natural sentence."""
    return payment_email.extract_email(text)


def create_and_email(email: str, service: str, prefill: dict) -> dict:
    """Create booking_forms row with Unique ID REQ-XXXX and email the form link."""
    now = int(time.time())
    expires = now + FORM_TTL
    def save(c):
        req_id = _new_req_id(c)
        tok = issue_token(req_id, expires)
        c.insert('booking_forms', {
            'id': req_id, 'token': tok, 'service': service,
            'email': email, 'payload': json.dumps(prefill or {}),
            'reference': None, 'state': 'Open', 'created': now, 'expires': expires,
        })
        return req_id, tok
    req_id, tok = care.transact(save, guards=[])
    url = f'{base_origin()}/book?token={tok}'
    msg = EmailMessage()
    msg['To'] = email
    msg['Subject'] = f'CarePlus booking form | {req_id}'
    summary_bits = [f'Service: {service}']
    if prefill.get('name'):
        summary_bits.append(f"Patient: {prefill['name']}")
    if prefill.get('age') is not None:
        summary_bits.append(f"Age: {prefill['age']}")
    if prefill.get('mobile'):
        summary_bits.append(f"Mobile: ••••••{str(prefill['mobile'])[-4:]}")
    if prefill.get('kind'):
        summary_bits.append(f"Bed type: {prefill['kind']}")
    if prefill.get('test'):
        summary_bits.append(f"Lab test: {prefill['test']}")
    if prefill.get('arrival'):
        summary_bits.append(f"Preferred time: {prefill['arrival'].replace('T', ' ')} IST")
    if prefill.get('days'):
        summary_bits.append(f"Stay: {prefill['days']} day(s)")
    msg.set_content(
        f'Unique Booking Form ID: {req_id}\n\n'
        'Please open the link below within 30 minutes to complete your details.\n'
        f'Booking form: {url}\n\n'
        + '\n'.join(summary_bits)
        + '\n\nAfter you submit the form, your payment link will be sent to this email only.\n'
        f'Keep ID {req_id} handy — call Vani anytime with this ID to confirm payment status.'
    )
    payment_email.transmit(msg)
    return {'id': req_id, 'url': url, 'email': email, 'service': service}


def linked_req_id(c, reference: str) -> str | None:
    if not c.has_table('booking_forms') or not reference:
        return None
    row = c.select('booking_forms', ['id'], {'reference': reference}, limit=1).fetchone()
    return row[0] if row else None


def lookup_status(raw_id: str, lang: str = 'en') -> dict:
    """Status-only lookup by REQ-XXXX or VAN-/A/LAB-/TRIP-XXXX (no PII leaked)."""
    en = lang == 'en'
    clean_id = str(raw_id or '').strip().upper()
    ref = clean_id
    with care.connect(readonly=True) as c:
        if clean_id.startswith('REQ-') and c.has_table('booking_forms'):
            row = c.select('booking_forms', ['reference', 'state', 'expires'], {'id': clean_id}).fetchone()
            if not row:
                return booking.result(
                    f'I could not find booking ID {speak_id(clean_id)}. Please check your email or say talk to reception.'
                    if en else f'आईडी {clean_id} नहीं मिली। कृपया ईमेल जाँचें या रिसेप्शन से बात करें।'
                )
            linked, fstate, fexp = row
            if not linked:
                if fexp and int(fexp) < int(time.time()):
                    return booking.result(
                        f'Form {speak_id(clean_id)} expired before submission. Say book a bed, doctor, or lab test to get a fresh form link.'
                    )
                return booking.result(
                    f'Your form {speak_id(clean_id)} has not been submitted yet. Please open the link sent to your email to finish your details.'
                )
            ref = linked
        pay_row = c.select('desk_payments', ['reference', 'token', 'amount', 'state', 'link_id', 'order_id', 'mode', 'booking_state'],
                           {'reference': ref}, limit=1).fetchone()
        active = services.existing(c, ref, include_holds=True)
    if not pay_row and not active:
        return booking.result(
            f'I could not find booking ID {speak_id(clean_id)}. Please check the ID from your email or say talk to reception.'
            if en else f'आईडी {clean_id} नहीं मिली। कृपया ईमेल में दी गई आईडी जाँचें।'
        )
    if pay_row:
        p = {
            'reference': pay_row[0], 'token': pay_row[1], 'amount': pay_row[2],
            'state': pay_row[3], 'link_id': pay_row[4], 'order_id': pay_row[5],
            'mode': pay_row[6] or 'test', 'booking_state': pay_row[7],
        }
        if p['state'] == 'Pending' and not (p.get('link_id') or p.get('order_id')):
            return booking.result('Payment is pending. No online link is confirmed. Please check with reception before booking again.' if en else 'पेमेंट लिंक की पुष्टि नहीं हुई है। दोबारा बुकिंग से पहले रिसेप्शन से संपर्क करें।')
        if p['state'] == 'Pending' and (p.get('link_id') or p.get('order_id')):
            with care.connect(readonly=True) as conn:
                p=checkout.get(conn,ref,p['token'])
            try:
                reconciled = checkout.reconcile(p)
                p['state'] = reconciled['state']
            except Exception:
                pass
        if p['state'] in ('Test paid', 'Paid'):
            info_bits = ''
            if active:
                info_bits = f" {active['service']} ({active['resource']}), scheduled {booking.display(active['original'])} IST."
            return booking.result(
                f'Payment confirmed for {speak_id(ref)}.{info_bits} Full details and check-in pass are in your email.'
                if en else f'{ref} का भुगतान पक्का हो गया है।{info_bits} बाकी जानकारी ईमेल पर भेज दी गई है।',
                paidReference=ref,
            )
        if p['state'] == 'Pending':
            return booking.result(
                f'I found booking {speak_id(ref)}. Payment is still pending — please complete payment using the link sent to your email. Once paid, call back with this ID.'
                if en else f'{ref} मिल गया है। भुगतान अभी बाकी है — ईमेल में दिए लिंक से भुगतान करें।'
            )
        return booking.result(
            f'Booking {speak_id(ref)} status is {p["state"]}. Please check your email or speak with reception.'
        )
    return booking.result(
        f'Booking {speak_id(ref)} is confirmed. The full details have been sent to your email.'
    )


def choice_prompt(en, service, prefill=None):
    subject = {'Doctor': ('a doctor’s appointment', 'डॉक्टर का अपॉइंटमेंट'),
               'Bed': ('a bed', 'बेड'), 'Lab': ('a lab test', 'लैब टेस्ट'),
               'Ambulance': ('an ambulance', 'एम्बुलेंस')}.get(service)
    if service == 'Doctor' and prefill and prefill.get('doctor_name') and prefill.get('symptom_label'):
        intro = (
            f"Let’s book a doctor’s appointment — since you mentioned {prefill['symptom_label']}, "
            f"I can check Dr. {prefill['doctor_name']} for you. "
            if en else
            f"चलिए डॉक्टर का अपॉइंटमेंट बुक करते हैं — {prefill['symptom_label']} के लिए हम डॉक्टर {prefill['doctor_name']} को देख सकते हैं। "
        )
    elif service == 'Doctor' and prefill and prefill.get('doctor_name'):
        intro = (f"Let’s book an appointment with Dr. {prefill['doctor_name']}. "
                 if en else f"चलिए डॉक्टर {prefill['doctor_name']} का अपॉइंटमेंट बुक करते हैं। ")
    else:
        intro = '' if not subject else (f'Let’s book {subject[0]}. ' if en else f'चलिए {subject[1]} बुक करते हैं। ')
    return booking.result(
        intro + ('Would you like to give me the details here, or should I email you a form to fill out?'
                 if en else 'आप यहीं जानकारी देना चाहेंगे या मैं आपको ईमेल पर फॉर्म भेजूँ?'),
        step='choose-mode', service=service)


def route(sid: str, question: str, lang: str = 'en') -> dict | None:
    """Handle Voice-vs-Email choice, form email collection, and Unique ID lookup."""
    en = lang == 'en'
    clean = ' '.join((question or '').strip().split())
    low = clean.lower().rstrip('?.!।')
    now_m = time.monotonic()
    with _LOCK:
        _sweep(now_m)
        state = _VOICE_SESSIONS.get(sid)

    fresh = new_booking_request(low)
    if fresh and state and state['step'] != 'sending':
        clear(sid)
        state = None

    if state and _CANCEL_RE.fullmatch(low):
        clear(sid)
        return booking.result('Cancelled. Let me know if you need anything else.')

    # Active flow continuation
    if state:
        step = state['step']
        if step == 'lookup_id':
            found = extract_id(clean)
            if not found:
                return booking.result(
                    'Please say or type the unique ID from your email, like V-A-N 1-0-0-5 or R-E-Q 8-4-2-1, or say cancel.'
                    if en else 'कृपया ईमेल से यूनिक आईडी बताएं, जैसे V-A-N 1-0-0-5 या R-E-Q 8-4-2-1।',
                    step='lookup-id', service='Lookup',
                )
            clear(sid)
            import email_lookup
            return email_lookup.route(sid, found.lower(), lang)

        if step == 'choose_mode':
            supplied = _extract_inline_email(clean)
            if not supplied and re.fullmatch(r'[^ ]+ (?:at|एट) .+(?:dot|डॉट) [a-z]+',low):
                supplied=payment_email.address(clean)
            if (supplied or _EMAIL_CHOICE_RE.search(low) or re.search(r'\b(phone|mobile|fill|second)\b|फोन|मोबाइल',low)) and not re.search(r'\b(here|voice|on this call)\b|यहीं',low):
                if not payment_email.configured():
                    orig = state.get('original_query', '')
                    clear(sid)
                    return {'_continue_voice': True, 'original_query': orig,
                            '_notice': 'Email form delivery is unavailable right now, so let us complete it on this call.'}
                with _LOCK:
                    state.update(step='collect_email', expires=now_m + _VOICE_TTL)
                address = supplied or state.get('inline_email')
                if address:
                    return route(sid,address,lang)
                return booking.result(
                    'What email address should I send the form to?'
                    if en else 'ठीक है! बुकिंग फॉर्म किस ईमेल पर भेजूँ? बोलें या टाइप करें।',
                    step='form-email', service=state['service'],
                )
            if _VOICE_CHOICE_RE.search(low) or low in ('first','first option','tell you','on call'):
                orig = state.get('original_query', '')
                pf = dict(state.get('prefill') or {})
                clear(sid)
                return {'_continue_voice': True, 'original_query': orig, 'prefill': pf}
            # Don't trap callers in choose_mode when they describe a symptom or make ambient noise.
            import symptom_match
            if symptom_match.is_ambient(clean):
                out = symptom_match.ambient_reply(lang)
                out['reply'] += (' Whenever you are ready to book, let me know if you want to give details here or by email.'
                                 if en else ' जब तैयार हों, बताएं कि यहीं जानकारी देनी है या ईमेल फॉर्म चाहिए।')
                out.update(step='choose-mode', service=state['service'])
                return out
            if symptom_match.is_symptom_statement(clean) or symptom_match.identify_specialty(clean):
                with care.connect(readonly=True) as c_sym:
                    docs = care._cached_rows(c_sym, 'doctors', 60)
                follow = ('When you are ready, would you like to give me the details here, or should I email you a form?'
                          if en else 'जब तैयार हों, क्या आप यहीं विवरण देंगे या ईमेल पर फॉर्म भेजूँ?')
                sym = symptom_match.symptom_reply(sid, docs, clean, lang, extra_hint=follow)
                if sym:
                    if sym.get('suggestedDoctor'):
                        matched_doc = next((d for d in docs if d[0] == sym['suggestedDoctor']), None)
                        if matched_doc:
                            with _LOCK:
                                pf = state.setdefault('prefill', {})
                                pf['doctor'] = matched_doc[0]
                                pf['doctor_name'] = matched_doc[1]
                                pf['symptom_label'] = symptom_match.get_context(sid).get('symptom_label')
                                state['service'] = 'Doctor'
                                state['expires'] = now_m + _VOICE_TTL
                    sym.update(step='choose-mode', service=state['service'])
                    return sym
            return choice_prompt(en, state['service'], state.get('prefill'))

        if step == 'sending':
            return booking.result('The form email is being sent.', service=state['service'])
        if step == 'confirm_email' and not payment_email.confirmed(low):
            candidate = state.get('candidate')
            edited = payment_email.apply_email_edit(candidate, clean) if candidate else None
            if edited:
                with _LOCK:
                    state.update(step='confirm_email', candidate=edited, last_candidate=edited, expires=now_m + _VOICE_TTL)
                return booking.result(payment_email.confirm_prompt(edited, lang), step='email-confirm',
                                      service=state['service'], emailPreview=edited)
            with _LOCK:
                if candidate:
                    state['last_candidate'] = candidate
                state.pop('candidate', None)
                state['step'] = step = 'collect_email'
        if step == 'collect_email':
            if '@' not in clean and (_VOICE_CHOICE_RE.fullmatch(low) or low in ('on the call','on this call','continue here')):
                clear(sid)
                return {'_continue_voice':True,'original_query':state['original_query']}
            # Support spoken corrections ("replace section with saksham") even after saying "no"
            prev_email = state.get('last_candidate')
            edited = payment_email.apply_email_edit(prev_email, clean) if prev_email else None
            if edited:
                with _LOCK:
                    state.update(step='confirm_email', candidate=edited, last_candidate=edited, expires=now_m + _VOICE_TTL)
                return booking.result(payment_email.confirm_prompt(edited, lang), step='email-confirm',
                                      service=state['service'], emailPreview=edited)
            # Allow caller to add extra details alongside email or in between.
            extra_slots = booking._extract_bed_slots(clean)
            if extra_slots:
                with _LOCK:
                    pf = state.setdefault('prefill', {})
                    for k, v in extra_slots.items():
                        if k == 'arrival':
                            pf['arrival'] = dt.datetime.fromtimestamp(v, care.now().tzinfo).strftime('%Y-%m-%dT%H:%M')
                        else:
                            pf.setdefault(k, v)
            addr = payment_email.address(clean) or _extract_inline_email(clean)
            if not addr:
                return booking.result(
                    'Got it. What email address should I send the booking form and payment link to?'
                    if (extra_slots and en) else
                    ('Please say or type a complete email address like name@gmail.com, or say cancel.'
                     if en else 'कृपया पूरा ईमेल पता बताएं या टाइप करें, या cancel कहें।'),
                    step='form-email', service=state['service'],
                )
            with _LOCK:
                state.update(step='confirm_email', candidate=addr, last_candidate=addr, expires=now_m + _VOICE_TTL)
            return booking.result(payment_email.confirm_prompt(addr,lang), step='email-confirm',
                                  service=state['service'], emailPreview=addr)
        if step == 'confirm_email':
            with _LOCK:
                if _VOICE_SESSIONS.get(sid) is not state or state['step'] != step:
                    return booking.result('Please check the current form request.')
                addr = state.pop('candidate')
                state['step'] = 'sending'
            try:
                created = create_and_email(addr, state['service'], state.get('prefill') or {})
            except Exception:
                with _LOCK:
                    state['step'] = 'choose_mode'
                return booking.result(
                    'Could not send the form email right now. Say here to continue on this call, or email to try again.'
                    if en else 'अभी ईमेल नहीं भेजा जा सका। क्या आप कॉल पर ही विवरण बताना चाहेंगे?',
                    step='choose-mode', service=state['service'],
                )
            clear(sid)
            rid = created['id']
            with _LOCK:
                _LAST_REQ[sid] = rid
            return booking.result(
                f'Done! Sent your booking form link to {mask_email(addr)}. '
                f'Your unique ID is {speak_id(rid)}. '
                'Open the email to finish details and pay online. Say check payment on this call once paid, or call back anytime with your ID.'
                if en else f'हो गया! {mask_email(addr)} पर फॉर्म लिंक भेजा गया है। आपकी यूनिक आईडी {rid} है।',
                step='', service=state['service'], formRequestId=rid, emailPreview=mask_email(addr),
            )

    # Fresh Unique ID status check ("I already have a booking" / "I paid" / direct REQ-XXXX)
    direct_id = extract_id(clean)
    if not fresh and direct_id and (direct_id.startswith('REQ-') or re.search(r'\b(paid|payment|status|confirmed|check|already|have)\b', low)):
        import email_lookup
        return email_lookup.route(sid, direct_id.lower(), lang)
    if not fresh and _ID_LOOKUP_TRIGGER.search(low):
        with _LOCK:
            recent_req = _LAST_REQ.get(sid)
        if not recent_req and re.search(r'\b(paid|payment)\b',low):
            import desk
            with care.connect(readonly=True) as c:
                owned=c.select('desk_payments',['1'],{'token':desk.token(sid)},limit=1).fetchone()
            if owned:return desk.payment_question(sid,clean,lang)
        if recent_req and re.search(r'\b(paid|payment|done|completed|check)\b', low):
            return lookup_status(recent_req, lang)
        with _LOCK:
            _VOICE_SESSIONS[sid] = {'step': 'lookup_id', 'expires': now_m + _VOICE_TTL}
        return booking.result(
            'Sure! Please tell me your unique booking ID from your email — for example, V-A-N 1-0-0-5 or R-E-Q 8-4-2-1.'
            if en else 'बिल्कुल! कृपया अपने ईमेल में दी गई यूनिक आईडी बताएं।',
            step='lookup-id', service='Lookup',
        )

    if fresh and payment_email.configured():
        service, prefill = _detect_service_and_prefill(clean, sid=sid)
        with _LOCK:
            _VOICE_SESSIONS[sid] = dict(step='choose_mode', service=service, prefill=prefill,
                original_query=clean, inline_email=_extract_inline_email(clean), expires=now_m+_VOICE_TTL)
        return choice_prompt(en, service, prefill)

    return None


def load_form(token: str) -> dict:
    req_id = verify_token(token)
    if not req_id:
        return {'ok': False, 'error': 'This booking form link is invalid or expired. Please call Vani for a new link.'}
    with care.connect(readonly=True) as c:
        row = c.select('booking_forms', ['id', 'service', 'email', 'payload', 'reference', 'state', 'expires'],
                       {'id': req_id}).fetchone()
        if not row:
            return {'ok': False, 'error': 'Booking form not found.'}
        fid, service, email, payload_s, ref, fstate, expires = row
        if ref:
            pay=c.select('desk_payments',['state','link_id','last_error','hold_until'],
                         {'reference':ref,'token':'form-'+fid}).fetchone()
            if not pay:
                message='Request recorded. Contact reception for approval status.'
            elif pay[0]!='Pending':
                message='Payment status: '+str(pay[0])
            elif pay[3] and pay[3]<=booking.stamp():
                message='Payment window closed. Check with reception before rebooking.'
            elif pay[2] and not pay[1]:
                message='Payment link creation could not be verified. Please contact reception with your booking ID.'
            elif fstate=='Link emailed':
                message='Payment link sent to '+mask_email(email)+'. Check your inbox and spam folder.'
            else:
                message='Payment link delivery is pending. Refresh for updates or contact reception with your ID.'
            return dict(ok=True,id=fid,reference=ref,emailMasked=mask_email(email),state=fstate,message=message)
        avail_types, full_types = booking._available_summary(c)
        # Query once for the next two weeks. services.available rechecks on submit.
        cutoff=booking.stamp()+1200
        today=services.local(cutoff).date()
        dates=[today+dt.timedelta(days=i) for i in range(15)]
        busy={(doc,services.epoch(day,clock)) for doc,day,clock in c.select('appointments',['doctor','date','time'],
              {'date':{'$in':list(map(str,dates))},'status':{'$in':['Confirmed','Awaiting payment']}})}
        offers=[a[0] for a in c.select('waitlist_alerts',['slot'],{'status':'Offered','expires':{'$gt':booking.stamp()}})]
        if offers:
            busy.update(c.select('waitlist_slots',['resource','start'],{'service':'Doctor','id':{'$in':offers}}))
        def openings(row):
            values=[]
            for day in dates:
                if str(day.weekday()) not in row[3]:continue
                for h in range(row[4],row[5]):
                    for m in (0,30):
                        at=services.epoch(str(day),f'{h:02}:{m:02}')
                        if at>=cutoff and (row[0],at) not in busy:
                            values.append(f'{day}T{h:02}:{m:02}')
                            if len(values)==20:return values
            return values
        doctors = [{'id': r[0], 'slots':openings(r), 'name': f'Dr. {r[1]}', 'specialty': r[2], 'fee': r[6]}
                   for r in c.select('doctors', order=[('id', 1)])]
        prices=dict(c.select('services',['name','rupees']))
        lab_tests = [{'name': name, 'department': dept, 'fee': prices.get(name, 0)}
                     for name, (dept, _) in labs.TESTS.items()]
    prefill = json.loads(payload_s) if isinstance(payload_s, str) else (payload_s or {})
    return {
        'ok': True, 'id': fid, 'service': service, 'emailMasked': mask_email(email),
        'prefill': prefill, 'reference': ref, 'state': fstate, 'expires': expires,
        'availableBedTypes': avail_types, 'fullBedTypes': full_types,
        'doctors': doctors, 'labTests': lab_tests,
    }


def _parse_local_dt(value: str) -> int:
    try:
        parsed = dt.datetime.strptime(str(value).strip(), '%Y-%m-%dT%H:%M')
        return int(parsed.replace(tzinfo=care.now().tzinfo).timestamp())
    except Exception:
        raise ValueError('Choose a valid future date and time (IST).')


def submit_form(token: str, data: dict) -> dict:
    req_id = verify_token(token)
    if not req_id:
        raise ValueError('This booking form link is invalid or expired.')
    if not isinstance(data, dict) or data.get('consent') is not True:
        raise ValueError('Please confirm consent to receive your booking and payment link by email.')
    name = ' '.join(str(data.get('name') or '').split())
    if not 2 <= len(name) <= 60:
        raise ValueError('Enter the patient’s full name (2–60 characters).')
    mobile = re.sub(r'\D', '', str(data.get('mobile') or ''))
    if not re.fullmatch(r'(?:91)?[6-9]\d{9}', mobile):
        raise ValueError('Enter a valid 10-digit Indian mobile number.')
    mobile = mobile[-10:]

    def tx(c):
        row = c.select('booking_forms', ['service', 'email', 'reference', 'state', 'expires'],
                       {'id': req_id}).fetchone()
        if not row:
            raise ValueError('Booking form not found.')
        service, email, existing_ref, fstate, expires = row
        if existing_ref:
            return {'already': True, 'reference': existing_ref, 'reqId': req_id, 'email': email, 'service': service}
        if expires and int(expires) < int(time.time()):
            raise ValueError('This form link has expired. Please call Vani again.')
        hold_until = booking.stamp() + 1200  # 20-minute payment hold
        now = booking.stamp()

        if service == 'Bed':
            kind = str(data.get('kind') or '').strip()
            if kind not in booking.KINDS:
                raise ValueError('Choose a valid bed type.')
            start = _parse_local_dt(data.get('arrival'))
            if start <= now:
                raise ValueError('Arrival time must be in the future.')
            days = int(data.get('days') or 1)
            if not 1 <= days <= 30:
                raise ValueError('Stay must be between 1 and 30 days.')
            age = int(data.get('age') if data.get('age') is not None else -1)
            if not 0 <= age <= 120:
                raise ValueError('Enter a valid patient age (0–120).')
            draft = {'kind': kind, 'arrival': start, 'days': days}
            if not booking.allocate(c, f'form-{req_id}', draft):
                avail, _ = booking._available_summary(c, exclude=kind, start=start, end=start + days * 86400)
                alt = f" Only {', '.join(avail)} available for those dates." if avail else ' No other bed types available.'
                raise ValueError(f'All {kind} beds are full for those dates.{alt}')
            ref = draft['id']
            c.update('bookings', {'patient': name, 'age': age, 'mobile': mobile,
                                  'status': 'Pending approval' if kind in ('ICU', 'Emergency') else 'Awaiting payment',
                                  'expires': hold_until}, {'id': ref})
            fee = int(draft['total'])
            detail = f'{kind} bed {draft["bed"]} for {days} day(s)'
            when_ts = start
            needs_approval = kind in ('ICU', 'Emergency')

        elif service == 'Doctor':
            doc_id = str(data.get('doctor') or '').strip()
            start = _parse_local_dt(data.get('arrival'))
            if start <= now:
                raise ValueError('Choose a future appointment slot.')
            cand = {'service': 'Doctor', 'resource': doc_id, 'action': 'book', 'start': start, 'name': name, 'mobile': mobile}
            if not services.available(c, cand, start):
                raise ValueError('That doctor slot is unavailable. Pick a valid half-hour slot during shift hours.')
            ref = services.apply(c, cand)
            if not ref:
                raise ValueError('Slot was just taken. Please pick another time.')
            c.update('appointments', {'status': 'Awaiting payment'}, {'id': ref})
            fee = int(cand['fee'])
            detail = cand['label']
            when_ts = start
            needs_approval = False

        elif service == 'Lab':
            test = str(data.get('test') or '').strip()
            if test not in labs.TESTS:
                raise ValueError('Choose a valid lab test.')
            start = _parse_local_dt(data.get('arrival'))
            if start <= now:
                raise ValueError('Choose a future lab slot.')
            cand = {'service': 'Lab', 'resource': test, 'action': 'book', 'start': start, 'name': name, 'mobile': mobile}
            if not services.available(c, cand, start):
                raise ValueError('That lab slot is unavailable. Pick another half-hour slot.')
            ref = services.apply(c, cand)
            if not ref:
                raise ValueError('Slot was just taken. Please pick another time.')
            c.update('labs', {'status': 'Awaiting payment'}, {'id': ref})
            fee = int(cand['fee'])
            detail = cand['label']
            when_ts = start
            needs_approval = False

        else:  # Ambulance
            pickup = ' '.join(str(data.get('pickup') or '').split())
            dest = ' '.join(str(data.get('destination') or '').split())
            if len(pickup) < 3 or len(dest) < 3:
                raise ValueError('Enter both pickup and destination addresses.')
            start = _parse_local_dt(data.get('arrival'))
            if start <= now:
                raise ValueError('Choose a future pickup time.')
            cand = {'service': 'Ambulance', 'action': 'book', 'start': start, 'pickup': pickup,
                    'destination': dest, 'name': name, 'mobile': mobile}
            if not services.available(c, cand, start):
                raise ValueError('No ambulance available at that time. Pick another slot.')
            ref = services.apply(c, cand)
            if not ref:
                raise ValueError('Ambulance was just booked. Please pick another time.')
            c.update('trips', {'status': 'Awaiting payment'}, {'id': ref})
            fee = int(cand['fee'])
            detail = cand['label']
            when_ts = start
            needs_approval = False

        deposit = min(fee, 500)
        owner = f'form-{req_id}'
        if not needs_approval:
            if not checkout.enabled() or fee<=0:
                raise ValueError('Online payment is unavailable. No booking was made. Please contact reception.')
            if service!='Bed' and when_ts-now<1080:
                raise ValueError('Choose a slot at least 18 minutes away for online payment.')
            c.insert('desk_payments', {
                'reference': ref, 'token': owner, 'amount': deposit, 'state': 'Pending',
                'booking_state': 'awaiting_payment', 'hold_until': hold_until,
                'notify_email': email, 'preference': 'Email', 'mode': checkout.mode(),
            })
            job=durable_jobs.enqueue(c,'create_email_link',ref,dict(owner=owner,reference=ref))
            durable_jobs.enqueue(c,'expire_hold',f'{ref}:{hold_until}',dict(reference=ref),hold_until)
        c.update('booking_forms', {'reference': ref, 'state': 'Submitted'}, {'id': req_id})
        return {
            'already': False, 'reference': ref, 'reqId': req_id, 'email': email,
            'service': service, 'detail': detail, 'when': when_ts,
            'deposit': deposit, 'owner': owner, 'holdUntil': hold_until,
            'needsApproval': needs_approval,'job':None if needs_approval else job,
        }

    saved = care.transact(tx,timeout=18,max_attempts=16)
    if saved.get('already'):
        return {
            'ok': True, 'already': True, 'reference': saved['reference'], 'reqId': req_id,
            'emailMasked': mask_email(saved['email']),
            'message': f'This form was already submitted. Your booking ID is {saved["reference"]}. Refresh to check delivery status.',
        }

    ref = saved['reference']
    if not saved['needsApproval']:
        checkout.start_form_job(saved['job'])
        return dict(ok=True,already=False,reference=ref,reqId=req_id,emailMasked=mask_email(saved['email']),
                    needsApproval=False,deliveryState='queued',
                    message=f"Booking {ref} is held pending payment. Your deposit link is queued for {mask_email(saved['email'])}. Check your inbox shortly. Please do not book twice.")
    msg = EmailMessage()
    msg['To'] = saved['email']
    msg['Subject'] = f'CarePlus approval request | {ref} (Ref: {req_id})'
    msg.set_content(f"Booking {ref} for {saved['detail']} at {booking.display(saved['when'])} IST requires approval. No payment is due yet.")
    try:
        payment_email.transmit(msg)
        note='Check your email for details.'
    except Exception:
        note='Email unavailable. Keep this ID for reception.'
    return dict(ok=True,already=False,reference=ref,reqId=req_id,emailMasked=mask_email(saved['email']),
                needsApproval=True,message=f'Request {ref} is pending approval. {note}')
