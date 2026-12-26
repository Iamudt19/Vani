"""Privacy-safe returning-patient booking lookup verified via Email OTP.

Never reveals whether an email has bookings before the 6-digit code is verified.
Uses HMAC-SHA256 digests, 5-minute OTP expiry, max 5 attempts, and a 60s send
cooldown. Supports both spoken and typed OTPs and emails, plus email-verified
cancellation for bookings owned by the verified address.
"""
from email.message import EmailMessage
import hashlib
import hmac
import os
import re
import secrets
import threading
import time

import booking
import care
import delivery
import payment_email
import services

OTP_TTL = 300
VERIFIED_TTL = 900
COOLDOWN = 60
MAX_ATTEMPTS = 5

_lock = threading.Lock()
_sessions = {}
_ephemeral_key = secrets.token_bytes(32)

_TRIGGER_RE = re.compile(
    r'\b(check my booking|existing booking|my booking|my bookings|my appointment|'
    r'my bed|my lab|my trip|my ambulance|my reservation|my payment|'
    r'find my booking|show my booking|lookup booking|look up booking|'
    r'status of my booking|when can i come|when is my|i have a booking)\b|'
    r'मेरी बुकिंग|मेरा अपॉइंटमेंट|कब आना',
    re.I,
)
_CANCEL_RE = re.compile(r'^(cancel|stop|never ?mind|exit|skip|रद्द|छोड़ो)$', re.I)


def _secret():
    return (os.getenv('VANI_SESSION_SECRET') or '').encode() or _ephemeral_key


def _digest(sid, value):
    return hmac.new(_secret(), f'email_lookup|{sid}|{value}'.encode(), hashlib.sha256).hexdigest()


def _mask_email(email):
    local, domain = email.split('@', 1)
    if len(local) <= 2:
        return local[0] + '***@' + domain
    return local[0] + '***' + local[-1] + '@' + domain


def _sweep(now):
    for key, state in list(_sessions.items()):
        if state.get('expires', 0) <= now:
            _sessions.pop(key, None)


def clear(sid):
    with _lock:
        _sessions.pop(sid, None)


def is_active(sid):
    now = int(time.time())
    with _lock:
        _sweep(now)
        state = _sessions.get(sid)
        return bool(state and state.get('step') in ('email', 'otp'))


def _send_otp(to_email, code):
    msg = EmailMessage()
    msg['To'] = to_email
    msg['Subject'] = 'Your Vani booking verification code'
    msg.set_content(
        f'Your CarePlus Hospital (Vani) verification code is: {code}\n\n'
        'This code expires in 5 minutes. Say or enter it in your active Vani call '
        'to view your existing bookings and payment status.\n'
        'If you did not request this code, you can safely ignore this email.'
    )
    payment_email.transmit(msg)


def _fetch_bookings_for_email(email, question=''):
    """Return all active/recent bookings and payment records linked to email."""
    q = (question or '').lower()
    want_bed = bool(re.search(r'\b(bed|room|stay|ward|icu)\b', q))
    want_doc = bool(re.search(r'\b(doctor|appointment|opd|physician|specialist)\b', q))
    want_pay = bool(re.search(r'\b(pay|payment|deposit|paid|receipt|bill|amount)\b', q))
    want_lab = bool(re.search(r'\b(lab|test|scan|mri|xray|x-ray|blood)\b', q))
    want_amb = bool(re.search(r'\b(ambulance|trip|pickup|ride)\b', q))
    specific = want_bed or want_doc or want_pay or want_lab or want_amb

    target = email.strip().lower()
    items = []
    with care.connect(readonly=True) as c:
        rows = c.select(
            'desk_payments',
            ['reference', 'amount', 'state', 'preference', 'notify_email', 'payment_id'],
            order=[('_order', -1)],
            limit=200,
        ).fetchall()
        seen = set()
        for ref, amount, pstate, pref, notify_email, _pid in rows:
            if not notify_email or notify_email.strip().lower() != target or ref in seen:
                continue
            seen.add(ref)
            active = services.existing(c, ref, include_holds=True)
            svc = active['service'] if active else ('Bed' if ref.startswith('VAN-') else 'Lab' if ref.startswith('LAB-') else 'Ambulance' if ref.startswith('TRIP-') else 'Doctor')
            if specific:
                if svc == 'Bed' and not (want_bed or want_pay):
                    continue
                if svc == 'Doctor' and not (want_doc or want_pay):
                    continue
                if svc == 'Lab' and not (want_lab or want_pay):
                    continue
                if svc == 'Ambulance' and not (want_amb or want_pay):
                    continue
            when_str = booking.display(active['original']) + ' IST' if active else 'not active'
            resource = active.get('resource') if active else 'released'
            patient_name = ''
            if active:
                tbl = {'Bed': 'bookings', 'Doctor': 'appointments', 'Lab': 'labs', 'Ambulance': 'trips'}.get(svc)
                if tbl:
                    prow = c.select(tbl, ['patient'], {'id': ref}).fetchone()
                    if prow and prow[0]:
                        patient_name = str(prow[0])
            if pstate in ('Test paid', 'Paid'):
                pay_str = f'₹{amount} deposit verified'
            elif pref == 'Reception':
                pay_str = f'₹{amount} due at reception'
            else:
                pay_str = f'₹{amount} payment {str(pstate).lower()}'
            items.append(dict(reference=ref, service=svc, resource=resource, patient=patient_name,
                              when=when_str, payment=pay_str, state=pstate,
                              status=active.get('status', 'Confirmed') if active else 'Inactive'))
    return items


def _format_summary(items, lang='en'):
    if not items:
        return (
            'Your email is verified, but I did not find any bookings linked to that address. '
            'If you booked with a different email, say it now or contact reception.'
            if lang == 'en'
            else 'आपका ईमेल सत्यापित हो गया है, लेकिन इस ईमेल पर कोई बुकिंग नहीं मिली।'
        )
    parts = []
    for item in items[:5]:
        who = f" for {item['patient']}" if item.get('patient') else ''
        parts.append(f"{item['reference']}{who} ({item['service']} · {item['resource']}, {item['when']}, {item['payment']})")
    more = f' (+{len(items)-5} more)' if len(items) > 5 else ''
    return (
        f"Email verified. Here are your bookings: {'; '.join(parts)}{more}. "
        'You can ask about any bed, doctor appointment, payment, or say cancel followed by the booking ID.'
        if lang == 'en'
        else f"ईमेल सत्यापित। आपकी बुकिंग: {'; '.join(parts)}{more}।"
    )


def route(sid, question, lang='en'):
    if not sid or not isinstance(question, str):
        return None
    en = lang == 'en'
    now = int(time.time())
    clean = question.strip().lower().rstrip('?.!।')

    with _lock:
        _sweep(now)
        state = _sessions.get(sid)

    if state and state.get('step') in ('email', 'otp') and _CANCEL_RE.match(clean):
        clear(sid)
        return booking.result('Booking lookup cancelled.' if en else 'बुकिंग जाँच रद्द की गई।')

    # Already verified: answer follow-ups & email-verified cancel
    if state and state.get('step') == 'verified':
        if re.search(r'\b(book a|new booking|schedule a|another booking)\b', clean):
            return None
        pending_cancel = state.get('pending_cancel')
        if pending_cancel:
            if re.match(r'^(yes|confirm|yes cancel|go ahead|हाँ|हां|haan)\b', clean):
                items = _fetch_bookings_for_email(state['email'], '')
                owned = any(item['reference'] == pending_cancel for item in items)
                with _lock:
                    state.pop('pending_cancel', None)
                if not owned:
                    return booking.result('That booking is not linked to your verified email.', step='')
                def do_cancel(c):
                    old = services.existing(c, pending_cancel, include_holds=True)
                    if not old:
                        return None
                    res = services.apply(c, dict(old, key=pending_cancel, action='cancel'))
                    if res:
                        import notifications
                        notifications.queue_waitlist_alerts(c)
                    return res
                cancelled = care.transact(do_cancel)
                refreshed = _fetch_bookings_for_email(state['email'], '')
                if cancelled:
                    return booking.result(f'Booking {pending_cancel} has been cancelled.',
                                          step='', verified=True, bookings=refreshed)
                return booking.result(f'Could not cancel {pending_cancel}. Please contact reception.',
                                      step='', verified=True, bookings=refreshed)
            with _lock:
                state.pop('pending_cancel', None)
            return booking.result('Cancellation aborted. Your booking is unchanged.', step='', verified=True)
        if re.search(r'\bcancel\b', clean):
            ref = services.reference(clean)
            items = _fetch_bookings_for_email(state['email'], '')
            if ref and any(item['reference'] == ref and item['status'] != 'Inactive' for item in items):
                with _lock:
                    state['pending_cancel'] = ref
                    state['expires'] = now + VERIFIED_TTL
                return booking.result(
                    f'Are you sure you want to cancel booking {ref}? Say yes to confirm or no to keep it.',
                    step='lookup-confirm', service='Lookup', verified=True, bookings=items,
                )
        new_email = payment_email.address(question)
        if new_email and new_email != state['email']:
            state = None
        elif _TRIGGER_RE.search(clean) or services.reference(clean) or re.search(r'\b(bed|doctor|appointment|payment|paid|deposit|lab|ambulance|when|time|status|details|receipt)\b', clean):
            items = _fetch_bookings_for_email(state['email'], question)
            return booking.result(_format_summary(items, lang), step='', verified=True,
                                  booking=items[0]['reference'] if items else None,
                                  bookings=items)
        else:
            return None

    # Not currently in lookup flow: check if caller wants to look up an existing booking
    if not state:
        if not (_TRIGGER_RE.search(clean) or services.reference(clean)):
            return None
        if not payment_email.configured():
            return booking.result(
                'Email verification is currently unavailable, so I cannot look up existing bookings right now. Please contact reception.'
                if en else 'ईमेल सत्यापन अभी उपलब्ध नहीं है। कृपया रिसेप्शन से संपर्क करें।'
            )
        candidate = payment_email.address(question)
        if not candidate:
            with _lock:
                _sessions[sid] = {'step': 'email', 'expires': now + OTP_TTL}
            return booking.result(
                'To check your existing bookings, please say or type the email address used for your booking.'
                if en else 'अपनी बुकिंग देखने के लिए कृपया अपना ईमेल पता बोलें या टाइप करें।',
                step='lookup-email', service='Lookup',
            )
        state = {'step': 'email', 'expires': now + OTP_TTL}

    step = state['step']

    if step == 'email':
        candidate = payment_email.address(question)
        if not candidate:
            return booking.result(
                'Please say your email like name at gmail dot com, or type it. Say cancel to stop.'
                if en else 'कृपया पूरा ईमेल बोलें या टाइप करें, या cancel कहें।',
                step='lookup-email', service='Lookup',
            )
        last_sent = state.get('last_sent', 0)
        if now - last_sent < COOLDOWN and state.get('email') == candidate:
            wait_s = max(1, COOLDOWN - (now - last_sent))
            return booking.result(
                f'Please wait {wait_s} seconds before requesting another code.'
                if en else f'नए कोड के लिए कृपया {wait_s} सेकंड प्रतीक्षा करें।',
                step='lookup-otp', service='Lookup', emailPreview=_mask_email(candidate),
            )
        code = str(100000 + secrets.randbelow(900000))
        try:
            _send_otp(candidate, code)
        except Exception:
            return booking.result(
                'I could not send the verification email right now. Please try again in a minute or contact reception.'
                if en else 'सत्यापन ईमेल नहीं भेजा जा सका। कृपया एक मिनट बाद प्रयास करें।',
                step='lookup-email', service='Lookup',
            )
        with _lock:
            _sessions[sid] = {
                'step': 'otp',
                'email': candidate,
                'code_hash': _digest(sid, code),
                'attempts': 0,
                'last_sent': now,
                'expires': now + OTP_TTL,
            }
        masked = _mask_email(candidate)
        return booking.result(
            f'I’ve sent a 6-digit verification code to {masked}. You can say it out loud or type it.'
            if en else f'{masked} पर 6 अंकों का कोड भेजा गया है। इसे बोलें या टाइप करें।',
            step='lookup-otp', service='Lookup', emailPreview=masked,
        )

    if step == 'otp':
        if re.search(r'\b(resend|send again|new code)\b', clean):
            if now - state.get('last_sent', 0) < COOLDOWN:
                wait_s = max(1, COOLDOWN - (now - state.get('last_sent', 0)))
                return booking.result(f'Please wait {wait_s} seconds before requesting a new code.',
                                      step='lookup-otp', service='Lookup')
            code = str(100000 + secrets.randbelow(900000))
            try:
                _send_otp(state['email'], code)
            except Exception:
                return booking.result('Could not resend the code right now. Please try again shortly.',
                                      step='lookup-otp', service='Lookup')
            with _lock:
                state.update(code_hash=_digest(sid, code), attempts=0, last_sent=now, expires=now + OTP_TTL)
            return booking.result(f'A new 6-digit code was sent to {_mask_email(state["email"])}. Say or type it.',
                                  step='lookup-otp', service='Lookup')

        digits = delivery.spoken_digits(question)
        if len(digits) != 6:
            return booking.result(
                'Please say or type the 6-digit code sent to your email, or say resend.'
                if en else 'ईमेल पर भेजा गया 6 अंकों का कोड बोलें या टाइप करें।',
                step='lookup-otp', service='Lookup',
            )
        attempts = state.get('attempts', 0) + 1
        if not hmac.compare_digest(_digest(sid, digits), state.get('code_hash', '')):
            if attempts >= MAX_ATTEMPTS:
                clear(sid)
                return booking.result(
                    'Too many incorrect attempts. Please start the booking lookup again.'
                    if en else 'बहुत अधिक गलत प्रयास। कृपया फिर से शुरू करें।',
                )
            with _lock:
                state['attempts'] = attempts
            return booking.result(
                f'That code did not match ({MAX_ATTEMPTS - attempts} tries left). Please try again or say resend.'
                if en else f'कोड मेल नहीं खाया ({MAX_ATTEMPTS - attempts} प्रयास शेष)।',
                step='lookup-otp', service='Lookup',
            )

        with _lock:
            _sessions[sid] = {
                'step': 'verified',
                'email': state['email'],
                'expires': now + VERIFIED_TTL,
            }
        items = _fetch_bookings_for_email(state['email'], '')
        return booking.result(_format_summary(items, lang), step='', verified=True,
                              booking=items[0]['reference'] if items else None,
                              bookings=items)

    return None

