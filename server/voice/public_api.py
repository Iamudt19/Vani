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
import conversation_context
import request_control
import reply_policy
import doctor_navigation
import v8_directory

_ephemeral_secret = secrets.token_bytes(32)
_limits = OrderedDict()
_lock = threading.Lock()
_bound_sessions = {}
_prefetch_cache: dict[str, tuple[float, dict]] = {}
_prefetch_lock = threading.Lock()


def symptom_reply(draft=None, *, third_person=False):
    msg = (
        "I'm sorry to hear that. I cannot diagnose conditions or confirm specific specialist coverage for it here — "
        "reception can help guide you to the right care. Would you like to speak with reception or arrange a general consultation?"
        if third_person else
        "I'm sorry to hear that. I cannot diagnose conditions or confirm specific specialist coverage for it here — "
        "reception can help guide you to the right care. Would you like to speak with reception or book a general consultation?"
    )
    result=booking.result(msg,symptom=True)
    if draft:
        state=json.loads(draft[0])
        result.update(step=state.get('step',''),service=state.get('service','Bed'))
        if state.get('expires'):
            result['holdUntil']=state['expires']
    return result


_EXPLICIT_BOOKING_RE = re.compile(
    r'\b(?:book|reserve|schedule|arrange|want|need)\b.{0,30}\b(?:bed|room|icu|ward|ambulance|lab|test|scan|mri|x-?ray|appointment)\b',
    re.I,
)
_THIRD_PERSON_RE = re.compile(r'\b(?:friend|brother|sister|father|dad|mother|mom|wife|husband|son|daughter|parent|patient|relative|someone|him|her)\b', re.I)


def contextual_reply(sid, question, previous='', draft=None, connection=None):
    """Interpret language with Gemini; only trusted handlers may supply facts."""
    cancelled = request_control.cancel_request(sid, question)
    if cancelled:
        return cancelled
    if not desk.checker.check_sync(question).matched:
        navigation = doctor_navigation.answer(question, connection, sid)
        if navigation:
            if (not draft and conversation_context.reports_symptom(question)
                    and re.search(r'\b(?:i have|i feel|i am having|i\x27m having|i am suffering)\b|मुझे|मेरा|मरीज़ को', question, re.I)):
                navigation = dict(navigation)
                prefix = 'मुझे अफ़सोस है कि आप अस्वस्थ हैं। ' if re.search(r'[\u0900-\u097f]', question) else "I'm sorry you're feeling unwell. "
                navigation['reply'] = prefix + navigation['reply']
            if draft:
                state = json.loads(draft[0])
                navigation.update(step=state.get('step', ''), service=state.get('service', 'Bed'))
            return navigation
    if (conversation_context.reports_symptom(question)
            and not desk.checker.check_sync(question).matched
            and not _EXPLICIT_BOOKING_RE.search(question)):
        return symptom_reply(draft, third_person=bool(_THIRD_PERSON_RE.search(question)))
    clean = ' '.join(question.casefold().split()).strip(' .!?')
    if not draft and (clean in ('hello','hi','hey','namaste','नमस्ते') or
            re.fullmatch(r"(?:hey|hi|hello|namaste)?[,\s]*(?:my name is|i am|i'm|this is)\s+[a-z]{2,25}(?:\s+[a-z]{2,25})?", clean)):
        return None
    # Answer unambiguous, read-only directory questions locally before asking
    # a language provider to interpret them. Follow-ups and bookings retain
    # the context-aware path below.
    if (not draft and connection is not None
            and re.match(r'^(how many|how much|what|which|when|where|is|are|do you have|tell me|list|show)\b', clean)
            and re.search(r'\b(beds?|doctors?|nurses?|hospital|opd|hours|timings?|lunch|visitors?|registration|'
                          r'pharmacy|radiology|pathology|lab|blood test|mri|ct scan|x-ray|ecg|fees?|prices?|rates?|charges?)\b', clean)
            and not re.search(r'\b(book|reserve|schedule|cancel|reschedule|pay|payment|my|patient|it|that|this)\b', clean)):
        local = care.answer(question, previous, readonly=True, connection=connection, public=True)
        if local and not str(local.get('reply', '')).startswith('I could not find'):
            return local
    # These turns already have a deterministic booking handler. Avoid a
    # synchronous provider request before that handler can run.
    if (re.fullmatch(r"(?:i (?:want|need|would like) to |please )?(?:book|schedule|reserve) (?:an? |my )?appointment", clean)
            or (draft and clean in ('yes', 'yes please', 'yeah', 'okay', 'ok', 'sure'))):
        return None
    if draft:
        state = json.loads(draft[0])
        if state.get('step') == 'arrival':
            normalized = language.normalize(question, 'arrival')
            if (not booking.conversation.INFO.search(normalized)
                    and booking.parse_arrival(normalized, state.get('arrival_date')) is not None):
                # Keep an understood arrival answer in the existing booking
                # workflow instead of reclassifying it as a directory query.
                return None
    understood = conversation_context.interpret(sid, question, draft)
    if not understood:
        return None
    intent = understood['intent']
    if intent == 'cancel' or understood.get('action') == 'cancel':
        return request_control.cancel_request(sid, question, interpreted=True)
    if intent == 'emergency':
        return booking.result('For a possible emergency, call 112 for emergency services in India now. '
                              'Do not wait for registration, an appointment or a callback. '
                              'I cannot diagnose, provide emergency treatment or dispatch help.', safety=True)
    if intent == 'symptom':
        if _EXPLICIT_BOOKING_RE.search(question):
            return None
        navigation = doctor_navigation.answer(understood['normalized_query'], connection, sid)
        if navigation:
            return navigation
        return symptom_reply(draft, third_person=bool(_THIRD_PERSON_RE.search(question)))
    if intent == 'info':
        navigation = doctor_navigation.answer(understood['normalized_query'], connection, sid)
        if navigation:
            return navigation
        verified = care.answer(understood['normalized_query'], previous,
                               readonly=True, connection=connection, public=True)
        if str(verified.get('reply', '')).startswith('I could not find'):
            return booking.result('That information is not available in our verified hospital data. '
                                  'Please contact reception for confirmation.')
        return verified
    return None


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
    import transcription
    return dict(workflow=workflow(), bookingEnabled=workflow() == 'booking',
                smsConfigured=bool(sms_configured()), emailConfigured=payment_email.configured(),
                paymentsConfigured=checkout.enabled(), afterHours=is_after_hours(),
                livekitConfigured=livekit_token.configured(),
                multilingualSttConfigured=transcription.configured(),
                geminiConfigured=gemini_router.configured(),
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
    # Public summaries have a separate endpoint. Patient records and mutations
    # always require staff authorization, including when no token is configured.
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


_conversation_languages = OrderedDict()


def answer(sid, question, previous='', lang='en', mailbox=None, *, async_otp=False):
    """Apply per-turn language selection around the existing booking engine."""
    with _lock:
        saved = _conversation_languages.get(sid)
    if saved and saved[2] <= time.monotonic():
        saved = None
    fallback = lang if lang in language.SUPPORTED else 'en'
    # Only inherit a prior non-English session language on neutral input
    # (numbers/codes/emails). Never trap an English caller in Hindi!
    if saved and fallback == 'en' and saved[0] != 'en' and not re.search(r'[a-zA-Z]{2,}', question or ''):
        fallback = saved[0]
    selected = language.detect_language(question, fallback)
    switch = language.requested_language(question)
    if switch:
        # Language selection is conversational: do not submit it to an OTP,
        # confirmation, email, or payment step as a patient answer.
        context = dict(saved[3]) if saved and saved[2] > time.monotonic() else {}
        with care.connect(readonly=True) as connection:
            draft = connection.select('booking_calls', ['state'], {'session': sid, 'expires': {'$gt': booking.stamp()}}).fetchone()
        if draft:
            state = json.loads(draft[0])
            context.update(step=state.get('step', ''), service=state.get('service', 'Bed'))
            if state.get('expires'):
                context['holdUntil'] = state['expires']
        result = booking.result({
            'en': 'I will reply in English. We can continue your current request.',
            'hi': 'मैं हिंदी में जवाब दूँगी। हम आपकी मौजूदा बातचीत जारी रख सकते हैं।',
            'kn': 'ನಾನು ಕನ್ನಡದಲ್ಲಿ ಉತ್ತರಿಸುತ್ತೇನೆ. ನಿಮ್ಮ ಈಗಿನ ವಿನಂತಿಯನ್ನು ಮುಂದುವರಿಸಬಹುದು.',
        }[switch])
        result.update(context)
    else:
        engine_question = question
        engine_lang = selected
        if selected == 'kn':
            engine_question = language.normalize(question, saved[1] if saved else '')
            # Business rules already work in English. Localize their output,
            # rather than falling into their existing Hindi else branches.
            engine_lang = 'en'
        with conversation_context.turn_scope():
            result = _answer(sid, engine_question, previous, engine_lang, mailbox, async_otp=async_otp)
        if selected == 'kn' or (selected in ('hi', 'hinglish') and not re.search(r'[\u0900-\u097F]', str(result.get('reply', '')))):
            result = language.translate(dict(result), selected)
        # Obstacle recovery: if a booking draft is still active and this turn hit
        # an error/detour/side-answer without cancelling or finishing, redirect the
        # caller seamlessly back to the exact step where they were interrupted.
        if (sid and isinstance(result, dict) and not result.get('step')
                and not result.get('booking') and not result.get('cancelled')
                and not result.get('safety') and not result.get('formRequestId')
                and not result.get('paidReference') and not result.get('receptionReference')):
            with care.connect(readonly=True) as rc:
                active_draft = rc.select('booking_calls', ['state'],
                                         {'session': sid, 'expires': {'$gt': booking.stamp()}}).fetchone()
            if active_draft:
                d_state = json.loads(active_draft[0])
                d_step = d_state.get('step', '')
                if d_step:
                    d_prompt = d_state.get('prompt') or ''
                    if not d_prompt:
                        try:
                            d_prompt = booking.prompt(d_state)
                        except Exception:
                            d_prompt = ''
                    result['step'] = d_step
                    result['service'] = d_state.get('service', 'Bed')
                    if d_state.get('expires'):
                        result['holdUntil'] = d_state['expires']
                    if d_prompt and d_prompt.lower()[:20] not in str(result.get('reply') or '').lower():
                        prefix = ' To continue your booking: ' if selected == 'en' else ' बुकिंग जारी रखने के लिए: '
                        result['reply'] = str(result.get('reply') or '').rstrip() + prefix + d_prompt
    result = reply_policy.apply(result)
    result['detectedLang'] = selected
    conversation_context.remember(sid, question, result,
                                  previous_step=saved[1] if saved else '')
    if sid:
        with _lock:
            context = {key: result[key] for key in ('step', 'service', 'holdUntil', 'topic') if key in result}
            _conversation_languages[sid] = (selected, result.get('step', ''), time.monotonic() + 1800, context)
            _conversation_languages.move_to_end(sid)
            while len(_conversation_languages) > 2048:
                _conversation_languages.popitem(last=False)
    return result


def _answer(sid, question, previous='', lang='en', mailbox=None, *, async_otp=False):
    """Use persisted local booking rules without the unsafe free-form staff path."""
    auto_lang = lang
    question = normalize_bed(question, previous)
    normalized = language.normalize(question, '') if auto_lang != 'en' else question
    lang = auto_lang
    clean = normalized.lower().strip(' .!?')
    if (desk.checker.check_sync(question).matched or
            re.search(r'^(?:an? |it.s an? |this is an? )?emergency$|\b(urgent ambulance|ambulance immediately|cannot breathe|chest pain)\b',clean)):
        return booking.result('For a possible emergency, call 112 for emergency services in India now. '
                              'Do not wait for registration, an appointment or a callback. '
                              'I cannot diagnose, provide emergency treatment or dispatch help.',safety=True)
    cancelled = request_control.cancel_request(sid, normalized)
    if cancelled:
        return cancelled
    blocked = re.search(r'\b(add|update|set|change).{0,35}(nurse|staff|fee|price|rate)|\b(discharge|admit|cleaned|maintenance)\b', clean)
    private = private_question(clean)
    if blocked or private:
        return booking.result('Please contact reception for staff operations or patient records. '
                              'Confidential patient information requires identity verification and appropriate authorization. '
                              'A name and phone number alone do not establish authorization to access someone else\'s records.')
    all_bed_rates = (re.search(r'\bbeds?\b',clean) and
                     re.search(r'\b(prices?|rates?|costs?|charges?)\b|how much',clean) and
                     not any(re.search(r'\b'+kind.lower()+r'\b',clean) for kind in booking.KINDS))
    demo = os.getenv('VANI_DEMO_MODE') == 'true'
    rates = {}
    bound = None
    with care.connect(readonly=True) as c:
        draft = c.select('booking_calls', ['state'], {'session': sid, 'expires': {'$gt': booking.stamp()}}).fetchone()
        if draft:
            failed_state=json.loads(draft[0])
            if 'sms_error' in failed_state:
                import twilio_support
                code=failed_state['sms_error']
                def clear_sms_error(conn):
                    current=conn.select('booking_calls',['state'],{'session':sid}).fetchone()
                    if current:
                        state=json.loads(current[0])
                        if state.get('sms_error')==code:
                            state.pop('sms_error',None)
                            conn.update('booking_calls',{'state':json.dumps(state)},{'session':sid})
                care.transact(clear_sms_error,guards=[])
                reason=twilio_support.error_message(code,hindi=lang!='en')
                return booking.result(('SMS could not be sent. ' if lang=='en' else 'एसएमएस नहीं भेजा गया। ')+reason,
                                      step='mobile',service=failed_state.get('service','Doctor'))
        doctor_booking = None
        draft_step = json.loads(draft[0]).get('step') if draft else None
        if (lang == 'en' and (not draft or draft_step == 'doctor')
                and (os.getenv('VANI_DEMO_MODE') == 'true' or sms_configured())
                and re.fullmatch(r"(?:i (?:want|need|would like) to |please )?(?:book|schedule|reserve) (?:an? |my )?appointment", clean)):
            started = services.start_doctor(sid, question)
            if started:
                demo_mode = os.getenv('VANI_DEMO_MODE') == 'true'
                return dict(started, smsEnabled=not demo_mode, demo=demo_mode, detectedLang=lang)
        if not draft or draft_step == 'doctor':
            follow = doctor_navigation.followup(sid, question, c, lang)
            if isinstance(follow, dict):
                return follow
            if isinstance(follow, str):
                question = normalized = follow
                clean = follow.casefold()
                if draft:
                    doctor_booking = follow
        small_talk = re.fullmatch(r"(?:i(?:'m| am) (?:having|drinking) (?:a |some )?(?:coffee|tea)|"
                                    r"(?:uh|um|hmm|yeah|yep|one moment|give me a moment|thank you|thanks))", clean)
        if small_talk and not (clean in ('yeah', 'yep') and not draft):
            state = json.loads(draft[0]) if draft else {}
            text = (('Would you like to continue your appointment request?' if state else
                     'Take your time. How can I help you with the hospital today?') if lang == 'en' else
                    'क्या आप अपॉइंटमेंट का अनुरोध जारी रखना चाहेंगे?')
            if state.get('prompt') and state.get('step') == 'doctor':
                text = ('Take your time. Which doctor or specialty would you like?' if lang == 'en' else
                        'कोई बात नहीं। किस डॉक्टर या विशेषज्ञ से मिलना है?')
            return booking.result(text, **({'step':state['step'], 'service':state.get('service','Doctor')} if state else {}))
        if not draft and not desk.checker.check_sync(question).matched:
            doctor_booking = doctor_navigation.booking_query(sid, question, c)
            if doctor_booking:
                question = doctor_booking
                normalized = doctor_booking
                clean = doctor_booking.lower().strip(' .!?')
        if not draft and not doctor_booking and not all_bed_rates:
            directory = v8_directory.answer(question, lang, c, sid, doctor_navigation._selection)
            if directory:
                return directory
        if re.fullmatch(r'(?:please )?(?:let me |can i |i want to )?(?:speak|talk|transfer|connect)(?: me)? (?:to|with) (?:the )?(?:billing|diagnostics|on.call|triage|nurse|lab|reception|receptionist|staff|human)(?: desk| team| line)?(?: please)?',clean):
            routed=desk.route(sid,question,lang,payments=False,draft_loaded=True,draft_row=draft)
            if routed:return routed
        contextual = None if doctor_booking or all_bed_rates else contextual_reply(sid, question, previous, draft, c)
        if contextual:
            return contextual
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
            # Serve speculative read-only prefetch hits instantaneously (zero DB wait).
            if not all_bed_rates and _safe_prefetchable(clean):
                pkey = f'{lang}:{clean}'
                with _prefetch_lock:
                    pentry = _prefetch_cache.get(pkey)
                if pentry and pentry[0] > time.monotonic():
                    return dict(pentry[1], prefetched=True)
        if all_bed_rates:
            for kind,rate in c.select('beds',['type','daily']):
                if kind in booking.KINDS and rate is not None:
                    rates.setdefault(kind,set()).add(rate)
        if not draft and clean in ('hello', 'hi', 'hey', 'namaste', 'नमस्ते'):
            res = language.translate(care.answer('hello', readonly=True, connection=c, public=True), lang)
            if is_after_hours():
                res['afterHours'] = True
                res['reply'] += (' OPD is currently closed. I can help with booking enquiries or record a request for reception. A recorded request does not schedule or guarantee a callback.'
                                 if lang == 'en' else ' ओपीडी अभी बंद है। मैं बुकिंग की जानकारी दे सकती हूँ या रिसेप्शन के लिए अनुरोध दर्ज कर सकती हूँ। अनुरोध दर्ज होने का मतलब कॉलबैक तय होना नहीं है।')
            return res
        _INFO_QUERY = re.match(r'^(how many|how much|what|which|when|where|is there|is a|are there|do you have|tell me|list|show|can you tell)\b', clean)
        _HOSPITAL_TOPIC = re.search(
            r'\b(blood test|cbc|thyroid|sugar|x-?ray|ecg|ultrasound|mri|ct scan|pathology|radiology|'
            r'pharmacy|medicine|billing counter|opd|lunch|visitors?|registration|timings?|hours|'
            r'doctors?|nurses?|beds?|departments?|services?|ambulance|prices?|rates?|fees?|charges?)\b',
            clean,
        )
        _BOOKING_INTENT = re.search(r'\b(book|reserve|schedule|cancel|reschedule|need to see|want to see|want a|need a)\b', clean)
        if not draft and not rates and (_INFO_QUERY or (_HOSPITAL_TOPIC and not _BOOKING_INTENT)):
            res = care.answer(normalized, previous, readonly=True, connection=c, public=True)
            # contextual_reply already tried interpretation for this turn.
            # Do not repeat a slow provider call after a failed lookup.
            out = language.translate(res, lang)
            out['detectedLang'] = lang
            return out
        if not demo and not rates and sms_configured():
            with _lock:
                exp = _bound_sessions.get(sid, 0)
            if exp > time.time():
                bound = (1,)
            else:
                bound = c.select('sms_calls',['1'],{'session':sid,'enabled':1,
                               'expires':{'$gt':int(time.time())+300}}).fetchone()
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
        # Payment links instruct this caller to check status. Prefer their
        # session-owned payment over the general form lookup prompt.
        owned = None
        if re.fullmatch(r'(?:check (?:my |the )?)?payment status',clean):
            with care.connect(readonly=True) as c:
                has_payment = c.select('desk_payments',['reference'],{'token':desk.token(sid)},limit=1).fetchone()
            if has_payment:
                owned = desk.payment_question(sid,question,lang)
        active_lookup = email_lookup.route(sid, question, lang) if email_lookup.is_active(sid) else None
        followup = bool(doctor_booking and doctor_navigation.is_followup(sid, doctor_booking))
        form_choice = None if owned or active_lookup else booking_forms.route(sid, question, lang, selected_doctor=followup)
        continue_voice = bool(form_choice and form_choice.get('_continue_voice'))
        if continue_voice:
            # Seamlessly continue voice booking using the caller's original request.
            question = form_choice.get('original_query') or question
            normalized = language.normalize(question, '') if auto_lang != 'en' else question
            clean = normalized.lower().strip(' .!?')
            form_choice = None
        payment = None if continue_voice else (
                   owned or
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
        return booking.result('I cannot diagnose symptoms or recommend treatment. Reception can help arrange a general physician visit. Would you like to book a doctor?')
    sms_ready = sms_configured()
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
        if (state.get('step') in ('confirm','email','email-confirm','checkout')
                and state.get('action','book')=='book' and not state.get('key')
                and state.get('kind') not in ('ICU','Emergency')):
            import public_checkout
            reply=public_checkout.handle(sid,question,lang,mailbox)
            return dict(reply,smsEnabled=True,demo=False)
    # Staff routing includes the deterministic emergency checker. Payment/email
    # requests occur only after explicit user choices in the existing workflow.
    if doctor_booking:
        chosen = booking.parse_arrival(question)
        if chosen:
            started = services.start_doctor(sid, question, selected_time=chosen)
            if started:
                return dict(started, smsEnabled=not demo, demo=demo, detectedLang=lang)
    result = desk.route(sid, question, lang, draft_loaded=True, draft_row=draft)
    if not result:
        result = booking.turn(sid, question, previous, lang, readonly=True, draft_loaded=True, draft_row=draft)
        if not demo:
            delivery.notify(sid, result, lang, async_send=async_otp)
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
    predictable = bool(re.fullmatch(
        r"(?:i (?:want|need|would like) to |please )?(?:book|schedule|reserve) (?:an? |my )?appointment|"
        r"yes(?: please)?|yeah|yep|okay|ok|sure|(?:yes[ .,!]+)?i would like (?:another time|a different time|the timings|the fees)",
        ' '.join(question.casefold().split()).strip(' .!?')))
    if needs_nlu and not predictable:
        import gemini_router
        if gemini_router.configured():
            d_obj = json.loads(draft[0]) if draft else {}
            d_step = d_obj.get('step', '')
            d_svc = d_obj.get('service', 'Bed' if d_obj else '')
            d_prompt = d_obj.get('prompt', '')
            parsed = conversation_context.interpret(sid, question, draft)
            if parsed and parsed['action'] == 'emergency':
                result = booking.result(
                    'For a possible emergency, call 112 for emergency services in India now. '
                    'Do not wait for registration, an appointment or a callback. '
                    'I cannot diagnose, provide emergency treatment or dispatch help.',
                    safety=True,
                )
            elif parsed and parsed['action'] == 'side_question':
                with care.connect(readonly=True) as c_side:
                    info_res = care.answer(parsed['normalized_query'], previous, readonly=True, connection=c_side, public=True)
                follow = f" Back to your booking: {d_prompt}" if d_prompt else ''
                result = booking.result(str(info_res.get('reply') or '') + follow,
                                        step=d_step, service=d_svc or info_res.get('topic', ''))
            elif parsed and (parsed['action'] == 'cancel' or parsed['intent'] == 'cancel'):
                cancelled = request_control.cancel_request(sid, question, interpreted=True)
                if cancelled:
                    result = cancelled
            elif parsed and parsed['normalized_query'].lower() != question.lower():
                nq = 'confirm' if parsed['action'] == 'confirm' else parsed['normalized_query']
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
    # Preserve booking identity in the existing payment ownership table. Do not
    # trigger optional email/SMS automatically from desk.record here.
    if ref:
        # subscribe owns its transaction; avoid nesting it in this one.
        def prepare_payment(c):
            active = services.existing(c, ref)
            checkout.prepare(c, desk.token(sid), ref, active, result)
            return active
        active = care.transact(prepare_payment)
        if active and mailbox:
            import reminders
            reminders.subscribe(mailbox, ref)
        if active and result.get('deposit'):
            result['state'] = active.get('status', 'Confirmed')
            result['reply'] += (' Payment is unpaid.' if lang == 'en' else ' भुगतान अभी बाकी है।')
            if result.get('deposit') and result.get('razorpay'):
                offered = payment_email.offer(desk.token(sid), ref, result['deposit'], lang)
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
