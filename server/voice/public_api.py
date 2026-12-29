"""Public caller policy. Staff operations remain separate from patient sessions."""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import uuid
from collections import OrderedDict

import booking
import care
import delivery
import desk
import language
import services
import checkout
import payment_email

_ephemeral_secret = secrets.token_bytes(32)
_limits = OrderedDict()
_lock = threading.Lock()
_bound_sessions = {}
_prefetch_cache: dict[str, tuple[float, dict]] = {}
_prefetch_lock = threading.Lock()


def _safe_prefetchable(clean: str) -> bool:
    if not clean or len(clean) < 4 or len(clean) > 120 or '@' in clean:
        return False
    if re.search(r'\b(book|reserve|schedule|cancel|reschedule|pay|paid|otp|code|mobile|email|my booking|check my)\b|\d{6}', clean):
        return False
    return bool(re.search(
        r'\b(bed|room|doctor|nurse|hospital|opd|timing|hour|open|close|lunch|visitor|address|'
        r'blood test|cbc|thyroid|sugar|mri|ct scan|x-?ray|ultrasound|ecg|lab|ambulance|'
        r'price|rate|cost|fee|charge|available|vacant|department|pharmacy|radiology|pathology)\b',
        clean,
    ))


def prefetch(question: str, lang: str = 'en') -> dict:
    """Speculatively warm static tables and cache read-only answers mid-utterance."""
    auto_lang = language.detect_language(question or '', lang)
    normalized = language.normalize(question or '', '') if auto_lang != 'en' else (question or '')
    clean = ' '.join(normalized.lower().strip(' .!?').split())
    if not _safe_prefetchable(clean):
        return {'warmed': False}
    now_m = time.monotonic()
    key = f'{auto_lang}:{clean}'
    with _prefetch_lock:
        hit = _prefetch_cache.get(key)
        if hit and hit[0] > now_m:
            return {'warmed': True, 'hit': True}
    try:
        with care.connect(readonly=True) as c:
            for tbl in ('hospital', 'doctors', 'departments', 'services'):
                care._cached_rows(c, tbl, 60)
            res = care.answer(normalized, '', readonly=True, connection=c, public=True)
        if res and not str(res.get('reply') or '').startswith('I could not find'):
            out = language.translate(res, auto_lang)
            out['detectedLang'] = auto_lang
            with _prefetch_lock:
                if len(_prefetch_cache) > 128:
                    for k in list(_prefetch_cache)[:32]:
                        _prefetch_cache.pop(k, None)
                _prefetch_cache[key] = (time.monotonic() + 8.0, out)
            return {'warmed': True, 'hit': False}
    except Exception:
        pass
    return {'warmed': False}


def workflow():
    return os.getenv('VANI_PUBLIC_WORKFLOW', 'directory')


def sms_configured():
    return (all(os.getenv('TWILIO_' + key) for key in ('ACCOUNT_SID', 'AUTH_TOKEN')) and
            bool(os.getenv('TWILIO_VERIFY_SERVICE_SID') or os.getenv('TWILIO_PHONE_NUMBER')))


def is_after_hours():
    """CarePlus OPD runs Mon-Sat, 08:00-20:00 IST by default."""
    now = care.now()
    return now.weekday() == 6 or now.hour < 8 or now.hour >= 20


def capabilities():
    import gemini_router
    import livekit_token
    return dict(workflow=workflow(), bookingEnabled=workflow() == 'booking',
                smsConfigured=bool(sms_configured()), emailConfigured=payment_email.configured(),
                paymentsConfigured=checkout.enabled(), afterHours=is_after_hours(),
                livekitConfigured=livekit_token.configured(),
                geminiConfigured=gemini_router.configured(),
                geminiLiveConfigured=gemini_router.configured(),
                geminiStatus=gemini_router.status())


def validate_config():
    if workflow() not in ('directory', 'booking'):
        raise ValueError('VANI_PUBLIC_WORKFLOW must be directory or booking')
    if workflow() == 'booking' and len(os.getenv('VANI_SESSION_SECRET', '')) < 32:
        raise ValueError('Booking mode requires VANI_SESSION_SECRET of at least 32 characters')
    if os.getenv('VANI_DEMO_MODE') == 'true' and os.getenv('VANI_STORAGE') == 'mongodb':
        if not os.getenv('MONGODB_DATABASE', '').startswith(('vani_demo_', 'vani_test_')):
            raise ValueError('Public demo OTP requires a separate vani_demo_ or vani_test_ database')


def secret():
    return os.getenv('VANI_SESSION_SECRET', '').encode() or _ephemeral_secret


def new_session(mailbox=None):
    expires = int(time.time()) + 7200
    # The browser's UUID4 is a private bearer capability for its reminder inbox.
    # Bind it into the signed session so renewal cannot select another inbox
    # without possession of that inbox's unguessable secret.
    if mailbox is not None and not isinstance(mailbox,str):
        raise ValueError('Invalid reminder capability')
    identity=uuid.uuid4() if mailbox is None else uuid.UUID(mailbox)
    if identity.version!=4:
        raise ValueError('Invalid reminder capability')
    value = identity.hex + '.' + str(expires)
    signature = hmac.new(secret(), value.encode(), hashlib.sha256).hexdigest()[:32]
    return dict(session=value + '.' + signature, expires=expires)


def valid_session(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{32}\.\d{10}\.[a-f0-9]{32}', value):
        return False
    body, signature = value.rsplit('.', 1)
    expires = int(body.rsplit('.', 1)[1])
    expected = hmac.new(secret(), body.encode(), hashlib.sha256).hexdigest()[:32]
    return time.time() < expires <= time.time() + 7201 and hmac.compare_digest(signature, expected)


def permit(key, *, count=60, seconds=60):
    """Per-process abuse backstop; use an edge limit for multiple instances."""
    now = time.monotonic()
    with _lock:
        while _limits and (next(iter(_limits.values()))[0] < now - seconds or len(_limits) > 4096):
            _limits.popitem(last=False)
        start, used = _limits.pop(key, (now, 0))
        if start < now - seconds:
            start, used = now, 0
        _limits[key] = (start, used + 1)
        return used < count


def admin(headers):
    # Open access by default per project configuration. Set
    # VANI_REQUIRE_ADMIN_AUTH=true with a 32+ char VANI_ADMIN_TOKEN to re-enable.
    if os.getenv('VANI_REQUIRE_ADMIN_AUTH', 'false').strip().lower() != 'true':
        return True
    expected = os.getenv('VANI_ADMIN_TOKEN', '')
    supplied = headers.get('Authorization', '')
    return bool(len(expected) >= 32 and hmac.compare_digest(supplied.encode(), ('Bearer ' + expected).encode()))


def private_question(question):
    text=question.lower()
    return bool(re.search(r'\b(patient records?|patient names?|list patients|all bookings)\b|'
                          r'\b(upcoming|future).{0,35}(reservations?|bookings?|appointments?)\b|'
                          r'\b(how many|list|show).{0,30}(appointments?|patients?)\b',text))


def normalize_bed(text, previous=''):
    # Correct the transcription only in an explicit bed reservation phrase.
    text = re.sub(r'\b(book|reserve|need|want)\s+((?:(?:one|a|an|the|this|general|private|icu|emergency)\s+)*)bit\b',
                  r'\1 \2bed', text, flags=re.I)
    clean = text.lower().strip()
    if previous in ('beds', 'free', 'used') and re.fullmatch(r'(?:please )?(?:book|reserve)(?: it| this| one)?(?: for me)?[.!?]?', clean):
        return 'book a bed'
    if previous == 'beds' and any(clean in (kind.lower(), kind.lower() + ' bed') for kind in booking.KINDS):
        return 'book a ' + clean + ' bed'
    return text


def caller_booking_answer(sid, clean, lang='en'):
    """Answer questions about the current caller's own booking (strictly session-scoped)."""
    ref = services.reference(clean)
    asking = bool(re.search(
        r'\b(when can i come|when do i come|when should i come|what time is my|when is my|'
        r'check my booking|my booking|booking status|booking details|my reservation|'
        r'confirm my booking|i have a booking|where do i come|which bed|my room)\b|'
        r'मेरी बुकिंग|कब आना',
        clean,
    ))
    if not asking and not ref:
        return None
    owner = desk.token(sid)
    with care.connect(readonly=True) as c:
        if ref:
            row = c.select('desk_payments', ['reference', 'amount', 'state', 'preference'],
                           {'token': owner, 'reference': ref}).fetchone()
        else:
            row = c.select('desk_payments', ['reference', 'amount', 'state', 'preference'],
                           {'token': owner}, order=[('_order', -1)], limit=1).fetchone()
        if not row:
            return None
        bref, amount, pstate, pref = row
        active = services.existing(c, bref, include_holds=True)
    if not active:
        return booking.result(
            f'Booking {bref} is no longer active. Please contact reception or make a new booking.'
            if lang == 'en' else f'बुकिंग {bref} अब सक्रिय नहीं है।'
        )
    when_str = booking.display(active['original'])
    resource = active.get('resource') or ''
    svc = active.get('service') or 'Booking'
    status_note = (
        f'Your {amount} rupee deposit is verified.'
        if pstate in ('Test paid', 'Paid')
        else 'You chose to pay at reception.'
        if pref == 'Reception'
        else 'Payment is still pending.'
    )
    if lang == 'en':
        text = f'Your {svc.lower()} booking {bref} ({resource}) is scheduled for {when_str} IST. {status_note}'
    else:
        text = f'आपकी {svc} बुकिंग {bref} ({resource}) {when_str} IST के लिए तय है।'
    return booking.result(text, booking=bref if pstate in ('Test paid', 'Paid') else None,
                          state=active.get('status', 'Confirmed'))


def answer(sid, question, previous='', lang='en', mailbox=None, *, async_otp=False):
    """Use persisted local booking rules without the unsafe free-form staff path."""
    auto_lang = language.detect_language(question, lang)
    question = normalize_bed(question, previous)
    normalized = language.normalize(question, '') if auto_lang != 'en' else question
    lang = auto_lang
    clean = normalized.lower().strip(' .!?')
    if (desk.checker.check_sync(question).matched or
            re.search(r'^(?:an? |it.s an? |this is an? )?emergency$|\b(urgent ambulance|ambulance immediately|cannot breathe|chest pain)\b',clean)):
        import booking_forms, symptom_match
        booking_forms.clear(sid)
        symptom_match.clear_context(sid)
        try:
            booking.end(sid)
        except Exception:
            pass
        return booking.result(symptom_match.emergency_reply(lang), safety=True, detectedLang=lang)
    blocked = re.search(r'\b(add|update|set|change).{0,35}(nurse|staff|fee|price|rate)|\b(discharge|admit|cleaned|maintenance)\b', clean)
    private = private_question(clean)
    if blocked or private:
        return booking.result('Please contact reception for staff operations or patient records.')
    all_bed_rates = (re.search(r'\bbeds?\b',clean) and
                     re.search(r'\b(prices?|rates?|costs?|charges?)\b|how much',clean) and
                     not any(re.search(r'\b'+kind.lower()+r'\b',clean) for kind in booking.KINDS))
    demo = os.getenv('VANI_DEMO_MODE') == 'true'
    rates = {}
    bound = None
    with care.connect(readonly=True) as c:
        draft = c.select('booking_calls', ['state'], {'session': sid, 'expires': {'$gt': booking.stamp()}}).fetchone()
        # Instant fast-path for friendly self-introductions (no DB writes / no Gemini).
        if not draft:
            _intro = re.fullmatch(r"(?:hey|hi|hello|namaste|good (?:morning|afternoon|evening))?[,\s]*(?:my name is|i am|i'm|this is)\s+([a-z\u0900-\u097f]{2,25}(?:\s+[a-z\u0900-\u097f]{2,25})?)", clean)
            if _intro and not re.search(r'\b(book|bed|doctor|lab|test|ambulance|pain|emergency|check|paid|cancel)\b', clean):
                caller_name = _intro[1].title()
                return booking.result(
                    f"Hello {caller_name}! You're speaking with CarePlus Hospital in Patna. How can I help you today?"
                    if lang == 'en' else f'नमस्ते {caller_name}! केयरप्लस हॉस्पिटल पटना में आपका स्वागत है। मैं आपकी क्या मदद कर सकती हूँ?',
                    topic='hospital', detectedLang=lang,
                )
            import symptom_match, booking_forms
            if not booking_forms.is_active(sid) and symptom_match.is_ambient(clean):
                return symptom_match.ambient_reply(lang)
            # If the caller says a mid-call greeting ("ok hello", "hello"), continue
            # where we left off instead of replaying the welcome menu.
            if symptom_match.is_mid_call_greeting(clean):
                if booking_forms.is_active(sid):
                    return booking.result(
                        "Yes, I'm here! Would you like to give me the booking details here, or should I email you a form?"
                        if lang == 'en' else 'जी, मैं सुन रही हूँ। क्या आप यहीं विवरण देंगे या ईमेल पर फॉर्म भेजूँ?',
                        step='choose-mode', service='Doctor', detectedLang=lang,
                    )
                resumed = symptom_match.resume_prompt(sid, lang)
                if resumed:
                    return resumed
            # Handle active symptom context follow-ups: "yes" (book with remembered doc + day/time),
            # "no / another doctor" (offer next matching specialist), or a day/time ("On Monday at like 14").
            if not booking_forms.is_active(sid):
                ctx = symptom_match.get_context(sid)
                recent_doc = ctx.get('doctor_name') and (time.monotonic() - ctx.get('last_symptom_at', 0) < 900)
                if recent_doc and (
                    clean in ('yes', 'yes please', 'yeah', 'yep', 'sure', 'ok', 'okay', 'please', 'go ahead', 'haan', 'han', 'ji', 'book it', 'yes book it', 'ok sure', 'okay sure')
                    or re.fullmatch(r"(?:i(?:'m| am)\s+)?(?:ok(?:ay)?|fine|good|sure|yes)(?:\s+with)?(?:\s+(?:dr\.?|doctor|him|her|that))?", clean)
                ):
                    parts = [f"book an appointment with doctor {ctx['doctor_name']}"]
                    if ctx.get('preferred_day'):
                        parts.append(f"on {ctx['preferred_day']}")
                    if ctx.get('preferred_hour') is not None:
                        parts.append(f"at {symptom_match._format_hour(ctx['preferred_hour']).lower()}")
                    normalized = ' '.join(parts)
                    question = normalized
                    clean = normalized
                elif recent_doc and re.search(
                    r'^(?:no|nope|not (?:that|him|her)|no thanks|nahi)\b|\b(?:another|other|different|else)\s+doctor\b|\bsomeone\s+else\b',
                    clean,
                ) and not re.search(r'\b(bed|room|lab|ambulance|cancel|stop)\b', clean):
                    docs_ctx = care._cached_rows(c, 'doctors', 60)
                    alt = symptom_match.next_doctor_reply(sid, docs_ctx, normalized, lang)
                    if alt:
                        return alt
                elif (recent_doc
                      and not re.search(r'\b(bed|room|lab|blood test|mri|ct scan|x-?ray|ultrasound|ecg|ambulance|book|reserve|schedule|cancel|reschedule|open|fix|set\s*up|appointment|slot|consultation)\b', clean)):
                    d_date = care.date_for(clean)
                    d_hour = symptom_match.parse_flexible_hour(clean)
                    if d_date or d_hour is not None:
                        docs_ctx = care._cached_rows(c, 'doctors', 60)
                        slot_res = symptom_match.match_slot_reply(sid, docs_ctx, normalized, d_date, d_hour, lang)
                        if slot_res:
                            return slot_res
                elif (recent_doc
                      and re.search(r'\b(book|schedule|reserve|fix)\b', clean)
                      and not re.search(r'\b(bed|room|lab|blood test|mri|ct scan|x-?ray|ultrasound|ecg|ambulance|doctor|appointment|slot|consultation)\b', clean)):
                    normalized = f"book an appointment with doctor {ctx['doctor_name']} {normalized}"
                    question = normalized
                    clean = normalized.lower().strip(' .!?')
            # Serve speculative read-only prefetch hits instantaneously (zero DB wait).
            if _safe_prefetchable(clean):
                pkey = f'{lang}:{clean}'
                with _prefetch_lock:
                    pentry = _prefetch_cache.get(pkey)
                if pentry and pentry[0] > time.monotonic():
                    return dict(pentry[1], prefetched=True)
        if not demo:
            with _lock:
                exp = _bound_sessions.get(sid, 0)
            if exp > time.time():
                bound = (1,)
            else:
                bound = c.select('sms_calls',['1'],{'session':sid,'enabled':1,
                               'expires':{'$gt':int(time.time())+300}}).fetchone()
                if bound:
                    with _lock:
                        _bound_sessions[sid] = time.time() + 3600
        if all_bed_rates:
            for kind,rate in c.select('beds',['type','daily']):
                if kind in booking.KINDS and rate is not None:
                    rates.setdefault(kind,set()).add(rate)
        if not draft and clean in ('hello', 'hi', 'hey', 'namaste', 'नमस्ते'):
            res = language.translate(care.answer('hello', readonly=True, connection=c, public=True), lang)
            if is_after_hours():
                res['afterHours'] = True
                res['reply'] += (' OPD is currently closed (Mon–Sat, 8 AM–8 PM IST). I can still book the next available slot or log a callback request for reception.'
                                 if lang == 'en' else ' ओपीडी अभी बंद है। मैं अगला उपलब्ध स्लॉट बुक कर सकती हूँ या रिसेप्शन के लिए कॉलबैक दर्ज कर सकती हूँ।')
            return res
        _INFO_QUERY = re.match(r'^(how many|how much|what|which|when|where|is there|is a|are there|do you have|tell me|list|show|can you tell)\b', clean)
        _HOSPITAL_TOPIC = re.search(
            r'\b(blood test|cbc|thyroid|sugar|x-?ray|ecg|ultrasound|mri|ct scan|pathology|radiology|'
            r'pharmacy|medicine|billing counter|opd|lunch|visitors?|registration|timings?|hours|'
            r'doctors?|nurses?|beds?|departments?|services?|ambulance|prices?|rates?|fees?|charges?)\b',
            clean,
        )
        _BOOKING_INTENT = re.search(
            r'\b(book|reserve|schedule|cancel|reschedule|fix|set\s*up|need to see|want to see|want to visit|want to consult|want a|need a)\b'
            r'|\bopen\s+(?:an?\s+|the\s+|my\s+)?(?:(?:new|doctor(?:\'s|s)?)\s+)*(?:appointment|slot|consultation|booking)\b',
            clean,
        )
        import booking_forms, email_lookup, symptom_match
        fresh = not draft and booking_forms.new_booking_request(normalized)
        if fresh:
            # A new request supersedes lookup contact, OTP and verified follow-up state.
            email_lookup.clear(sid)
        lookup = not fresh and (email_lookup.is_active(sid) or
                                (not booking_forms.is_active(sid) and email_lookup.requested(question)))
        if (not fresh and not lookup and not draft and not rates and not booking_forms.is_active(sid)
                and not _BOOKING_INTENT and not _INFO_QUERY and not _HOSPITAL_TOPIC
                and (symptom_match.is_symptom_statement(normalized) or symptom_match.identify_specialty(normalized))):
            docs = care._cached_rows(c, 'doctors', 60)
            sym = symptom_match.symptom_reply(sid, docs, normalized, lang)
            if sym:
                return sym
        if not fresh and not lookup and not draft and not rates and not booking_forms.is_active(sid) and not _BOOKING_INTENT and (_INFO_QUERY or _HOSPITAL_TOPIC):
            res = care.answer(normalized, previous, readonly=True, connection=c, public=True)
            if str(res.get('reply') or '').startswith('I could not find'):
                import gemini_router
                if gemini_router.configured():
                    parsed = gemini_router.route_intent(question)
                    if parsed and parsed['intent'] == 'emergency':
                        return booking.result('For a possible emergency, contact local emergency services immediately. This assistant cannot diagnose, provide emergency treatment or dispatch help.', safety=True)
                    if parsed and parsed['normalized_query'].lower() != normalized.lower():
                        retry = care.answer(parsed['normalized_query'], previous, readonly=True, connection=c, public=True)
                        if not str(retry.get('reply') or '').startswith('I could not find'):
                            res = retry
                            lang = parsed['lang']
            out = language.translate(res, lang)
            out['detectedLang'] = lang
            return out
    if rates:
        values = ', '.join(f'{kind} {min(rates[kind])}' if len(rates[kind])==1 else
                           f'{kind} {min(rates[kind])} to {max(rates[kind])}'
                           for kind in booking.KINDS if kind in rates)
        step = json.loads(draft[0]).get('step','') if draft else ''
        return language.translate(booking.result(f'Daily bed rates in rupees are {values}. Which type would you like?',step=step),lang)
    # A confirmed reservation has no booking draft. Continue its payment/email
    # conversation before the general-information and SMS-availability gates.
    # For example, "What email should I use?" must not leave the email step.
    if not draft:
        import booking_forms, email_lookup
        active_lookup = email_lookup.route(sid, question, lang) if lookup else None
        form_choice = None if active_lookup else booking_forms.route(sid, normalized if lang!='en' and (fresh or not booking_forms.is_active(sid)) else question, lang)
        continue_voice = bool(form_choice and form_choice.get('_continue_voice'))
        voice_prefill = (form_choice.get('prefill') or {}) if continue_voice else {}
        voice_note = ''
        if continue_voice:
            # Seamlessly continue voice booking using the caller's original request
            # plus any doctor/symptom/day/time remembered from earlier turns.
            question = form_choice.get('original_query') or question
            if voice_prefill.get('doctor_name') and voice_prefill['doctor_name'].lower() not in question.lower():
                question = f"book an appointment with doctor {voice_prefill['doctor_name']}"
                if voice_prefill.get('preferred_day'):
                    question += f" on {voice_prefill['preferred_day']}"
                if voice_prefill.get('preferred_hour') is not None:
                    hh = int(voice_prefill['preferred_hour'])
                    mm = round((voice_prefill['preferred_hour'] - hh) * 60)
                    ampm = 'am' if hh < 12 else 'pm'
                    h12 = hh % 12 or 12
                    question += f" at {h12}:{mm:02d} {ampm}"
                if voice_prefill.get('symptom_label'):
                    voice_note = (f"Since you mentioned {voice_prefill['symptom_label']}, I'll check Dr. {voice_prefill['doctor_name']}. "
                                  if lang == 'en' else f"{voice_prefill['symptom_label']} के लिए मैं डॉक्टर {voice_prefill['doctor_name']} के स्लॉट देख रही हूँ। ")
            normalized = language.normalize(question, '') if auto_lang != 'en' else question
            clean = normalized.lower().strip(' .!?')
            form_choice = None
        payment = None if continue_voice or (fresh and not form_choice) else (
                   active_lookup or
                   form_choice or
                   payment_email.route(desk.token(sid), question, lang, sid) or
                   desk.payment_question(sid, question, lang) or
                   caller_booking_answer(sid, clean, lang) or
                   email_lookup.route(sid, question, lang))
        if payment:
            payment['demo'] = demo
            payment['smsEnabled'] = bool(bound) if not demo else False
            pass_ref = payment.get('paidReference') or payment.get('receptionReference')
            if pass_ref:
                try:
                    import checkin
                    payment.update(checkin.pass_info(pass_ref))
                except Exception:
                    pass
            if sid:
                try:
                    import whisper
                    applied = whisper.apply_to_reply(desk.token(sid)[:8], payment, payment.get('detectedLang', lang))
                    if applied:
                        payment['_whisperNote'] = applied['note']
                except Exception:
                    pass
            return payment
    if not draft and re.search(r'\b(fever|cough|cold|diagnos|prescrib|medicine should)\b',clean):
        import symptom_match
        with care.connect(readonly=True) as c_sym:
            docs = care._cached_rows(c_sym, 'doctors', 60)
        sym = symptom_match.symptom_reply(sid, docs, normalized, lang)
        if sym:
            return sym
        return booking.result("I can't diagnose symptoms or recommend treatment, but reception can gladly help arrange a general physician visit. Would you like to book a doctor?")
    sms_ready = sms_configured() or delivery.email_otp_mode()
    if not demo and not sms_ready:
        # Availability and directory questions remain usable; never silently use
        # mock verification against public patient data.
        if not draft and not re.search(r'\b(book|reserve|schedule|cancel|reschedule|want|need)\b', clean):
            return language.translate(care.answer(normalized, previous, readonly=True,public=True), lang)
        return booking.result('Booking verification is unavailable. Please contact reception; no booking was made.', unavailable=True)
    if demo or not bound:
        delivery.bind(sid, not demo)
        if not demo:
            with _lock:
                _bound_sessions[sid] = time.time() + 3600
    if draft and not demo:
        state=json.loads(draft[0])
        if state.get('step') == 'otp-email':
            import payment_email as _pe, booking_forms as _bf
            if clean in ('cancel', 'stop', 'cancel booking', 'रद्द'):
                booking.end(sid)
                return booking.result('Cancelled. No OTP was sent.')
            addr = _pe.apply_email_edit(state.get('email'), question) or _pe.address(question) or _pe.extract_email(question)
            if not addr:
                return booking.result(
                    'Please say or type a valid email address (like name@gmail.com) so I can send your 6-digit OTP and payment link.'
                    if lang == 'en' else 'कृपया सही ईमेल पता बताएं या टाइप करें ताकि मैं ओटीपी और पेमेंट लिंक भेज सकूँ।',
                    step='otp-email', service=state.get('service', 'Doctor'), smsEnabled=False, demo=False,
                )
            def _save_and_issue(c):
                cur = c.select('booking_calls', ['state'], {'session': sid}).fetchone()
                if not cur:
                    return None
                sc = json.loads(cur[0])
                sc['email'] = addr
                sc['step'] = 'otp'
                code_val = delivery.issue(c, sid, sc)
                c.update('booking_calls', {'state': json.dumps(sc)}, {'session': sid})
                return code_val, sc.get('service', 'Doctor')
            issued = care.transact(_save_and_issue)
            if not issued:
                return booking.result('Your booking session expired. Please start again.')
            code_val, svc_name = issued
            out = booking.result('Sending verification code.', step='otp', service=svc_name, otp=code_val, smsEnabled=False, demo=False)
            delivery.notify(sid, out, lang)
            return out
        # Escape hatch: if the caller is stuck on mobile/OTP and asks to receive
        # the booking form by email instead, smoothly hand off to booking_forms!
        if (state.get('step') in ('mobile', 'otp')
                and re.search(r'\b(send|email|mail|form)\b', clean)
                and re.search(r'\b(e-?mail|gmail|form|mail)\b|@', clean)
                and not re.fullmatch(r'(?:91)?[6-9]\d{9}', re.sub(r'\D', '', clean))):
            import booking_forms, payment_email as _pe
            if _pe.configured():
                addr = _pe.extract_email(question) or state.get('email')
                if addr:
                    prefill = {k: state[k] for k in ('name', 'age', 'mobile', 'kind', 'days') if state.get(k) is not None}
                    if state.get('resource') and state.get('service') == 'Doctor':
                        prefill['doctor'] = state['resource']
                    if state.get('start'):
                        import datetime as _dt
                        prefill['arrival'] = _dt.datetime.fromtimestamp(state['start'], care.now().tzinfo).strftime('%Y-%m-%dT%H:%M')
                    svc = state.get('service', 'Bed')
                    booking.end(sid)
                    created = booking_forms.create_and_email(addr, svc, prefill)
                    rid = created['id']
                    masked = booking_forms.mask_email(addr)
                    return booking.result(
                        f'Sent your {svc.lower()} booking form to {masked}. Your unique ID is {booking_forms.speak_id(rid)}. Open the email to finish booking without SMS verification.'
                        if lang == 'en' else f'{masked} पर बुकिंग फॉर्म भेज दिया गया है। आपकी यूनिक आईडी {rid} है।',
                        step='', service=svc, formRequestId=rid, emailPreview=addr,
                    )
        if (state.get('step') in ('confirm','email','email-confirm','checkout')
                and state.get('action','book')=='book' and not state.get('key')
                and state.get('kind') not in ('ICU','Emergency')):
            import public_checkout
            reply=public_checkout.handle(sid,question,lang,mailbox)
            return dict(reply,smsEnabled=True,demo=False)
    # Staff routing includes the deterministic emergency checker. Payment/email
    # requests occur only after explicit user choices in the existing workflow.
    result = desk.route(sid, question, lang, draft_loaded=True, draft_row=draft)
    if not result:
        result = booking.turn(sid, question, previous, lang, readonly=True, draft_loaded=True, draft_row=draft)
        if not demo:
            delivery.notify(sid, result, lang, async_send=async_otp)
    if locals().get('voice_note') and result and result.get('reply'):
        result['reply'] = voice_note + result['reply']
    # Context-aware Gemini NLU fallback: handles natural paraphrases, indirect
    # answers, and side questions mid-booking without forcing scripted keywords.
    reply_text = str((result or {}).get('reply') or '')
    needs_nlu = (
        reply_text.startswith((
            'I could not find',
            'I can help with hospital',
            "I didn't catch",
            'I didn’t catch',
            'Please repeat',
            'Please give a valid',
            'Please provide an age',
            'Number not accepted',
            'Unavailable.',
        ))
        or (draft and result and result.get('step') == json.loads(draft[0]).get('step'))
    )
    if needs_nlu:
        import gemini_router
        if gemini_router.configured():
            d_obj = json.loads(draft[0]) if draft else {}
            d_step = d_obj.get('step', '')
            d_svc = d_obj.get('service', 'Bed' if d_obj else '')
            d_prompt = d_obj.get('prompt', '')
            parsed = gemini_router.route_intent(question, step=d_step, service=d_svc, prompt=d_prompt)
            if parsed and parsed['action'] == 'emergency':
                result = booking.result(
                    'For a possible emergency, contact local emergency services immediately. '
                    'This assistant cannot diagnose, provide emergency treatment or dispatch help.',
                    safety=True,
                )
            elif parsed and parsed['action'] == 'side_question':
                with care.connect(readonly=True) as c_side:
                    info_res = care.answer(parsed['normalized_query'], previous, readonly=True, connection=c_side, public=True)
                follow = f" Back to your booking: {d_prompt}" if d_prompt else ''
                result = booking.result(str(info_res.get('reply') or '') + follow,
                                        step=d_step, service=d_svc or info_res.get('topic', ''))
            elif parsed and parsed['normalized_query'].lower() != question.lower():
                nq = 'confirm' if parsed['action'] == 'confirm' else ('cancel' if parsed['action'] == 'cancel' else parsed['normalized_query'])
                retry = desk.route(sid, nq, 'en', draft_loaded=True, draft_row=draft)
                if not retry:
                    retry = booking.turn(sid, nq, previous, 'en', readonly=True, draft_loaded=True, draft_row=draft, slots=parsed.get('slots'))
                    if not demo:
                        delivery.notify(sid, retry, 'en', async_send=async_otp)
                if retry and not str(retry.get('reply') or '').startswith(('I could not find', 'I can help with hospital')):
                    result = language.translate(retry, parsed['lang'])
                    lang = parsed['lang']
    if not demo:
        result.pop('otp', None)
    ref = result.get('booking')
    notify_email = result.pop('_notifyEmail', None)
    # Preserve booking identity in the existing payment ownership table. Do not
    # trigger optional email/SMS automatically from desk.record here.
    if ref:
        import symptom_match
        symptom_match.clear_context(sid)
        # subscribe owns its transaction; avoid nesting it in this one.
        def prepare_payment(c):
            active = services.existing(c, ref)
            checkout.prepare(c, desk.token(sid), ref, active, result)
            return active
        active = care.transact(prepare_payment)
        if notify_email:
            with care.connect() as c:
                c.update('desk_payments', {'notify_email': notify_email},
                         {'reference': ref, 'token': desk.token(sid)})
        if active and mailbox:
            import reminders
            reminders.subscribe(mailbox, ref)
        if active and result.get('deposit'):
            result['state'] = active.get('status', 'Confirmed')
            result['reply'] += (' Payment is unpaid.' if lang == 'en' else ' भुगतान अभी बाकी है।')
            if result.get('deposit') and result.get('razorpay'):
                offered = payment_email.offer(desk.token(sid), ref, result['deposit'], lang, email=notify_email)
                result.update(step=offered['step'], service='Payment',
                              reply=result['reply'] + ' ' + offered['reply'])
            else:
                result['reply'] += (' You can pay at reception; online payment is unavailable.'
                                    if lang == 'en' else ' आप रिसेप्शन पर भुगतान कर सकते हैं; ऑनलाइन भुगतान उपलब्ध नहीं है।')
    if result.get('step') == 'otp':
        with care.connect(readonly=True) as c:
            current = c.select('booking_calls', ['state'], {'session': sid}).fetchone()
        if current:
            result['mobileSuffix'] = json.loads(current[0]).get('mobile', '')[-4:]
    result['smsEnabled'] = not demo
    result['demo'] = demo
    result['detectedLang'] = lang
    # Attach instant reception check-in QR pass when booking is confirmed/paid.
    pass_ref = result.get('paidReference') or result.get('receptionReference')
    if pass_ref:
        try:
            import checkin
            result.update(checkin.pass_info(pass_ref))
        except Exception:
            pass
    # Weave any pending staff whisper seamlessly into this turn's spoken reply.
    if sid:
        try:
            import whisper
            applied = whisper.apply_to_reply(desk.token(sid)[:8], result, lang)
            if applied:
                result['_whisperNote'] = applied['note']
        except Exception:
            pass
    return result
