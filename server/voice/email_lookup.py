"""Privacy-safe returning-patient booking lookup verified via Email OR Mobile OTP.

Supports:
- Looking up a specific booking reference (e.g. VAN1004 / VAN-1004, A05, LAB-1001,
  TRIP-1001) by matching either its registered email OR its registered 10-digit
  mobile number, then sending a 6-digit OTP via Gmail API or Twilio SMS.
- Looking up all bookings under a verified email (or mobile) for family/caregivers.
- Email/mobile-verified cancellation with explicit confirmation step.

Never reveals whether a booking exists with a given contact until the OTP matches.
Uses HMAC-SHA256 digests, 5-minute OTP expiry, max 5 attempts, and 60s cooldown.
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
import booking_forms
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
_recent = {}
_ephemeral_key = secrets.token_bytes(32)

_TRIGGER_RE = re.compile(
    r'\b(check (?:my |the )?booking|existing booking|my booking|my bookings|my appointment|'
    r'my bed|my lab|my trip|my ambulance|my reservation|my payment|'
    r'find (?:my |the )?booking|show (?:my |the )?booking|lookup booking|look up booking|'
    r'status of (?:my |the )?booking|when can i come|when is my|i have a booking)\b|'
    r'\b(existing appointment|already booked|booking (?:status|details|number|id)|check (?:an? |for )?booking)\b|'
    r'मेरी बुकिंग|मेरा अपॉइंटमेंट|कब आना',
    re.I,
)
_CANCEL_RE = re.compile(r'^(cancel|stop|never ?mind|exit|skip|रद्द|छोड़ो)$', re.I)


def requested(text):
    return bool(_TRIGGER_RE.search(text) and re.search(
        r'booking|appointment|reservation|already booked|बुकिंग|अपॉइंटमेंट',text,re.I) and not re.search(
        r'\b(cancel|reschedule|move|change|book a|new booking)\b|रद्द', text, re.I))


def _reference(text):
    return None if '@' in text else booking_forms.extract_id(text)


def _secret():
    return (os.getenv('VANI_SESSION_SECRET') or '').encode() or _ephemeral_key


def _digest(sid, value):
    return hmac.new(_secret(), f'booking_lookup|{sid}|{value}'.encode(), hashlib.sha256).hexdigest()


def _mask_email(email):
    local, domain = email.split('@', 1)
    return (local[0] + '***@' + domain) if len(local) <= 2 else (local[0] + '***' + local[-1] + '@' + domain)


def _mask_mobile(mobile):
    return f'+91 ••••••{mobile[-4:]}'


def _extract_mobile(text):
    digits = delivery.spoken_digits(text)
    if re.fullmatch(r'91[6-9]\d{9}', digits):
        return digits[-10:]
    if re.fullmatch(r'[6-9]\d{9}', digits):
        return digits
    return None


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
        return bool(state and state.get('step') in ('contact', 'confirm_email', 'otp'))


def _send_email_otp(to_email, code, ref=None):
    msg = EmailMessage()
    msg['To'] = to_email
    msg['Subject'] = f'Your Vani verification code{f" for {ref}" if ref else ""}'
    msg.set_content(
        f'Your CarePlus Hospital (Vani) verification code is: {code}\n\n'
        'This code expires in 5 minutes. Say or enter it in your active Vani call '
        'to access your booking details.\n'
        'If you did not request this code, ignore this email.'
    )
    payment_email.transmit(msg)


def _send_sms_otp(mobile, code, ref=None):
    label = f' for {ref}' if ref else ''
    delivery.send(mobile, f'Vani verification code{label}: {code}. Expires in 5 minutes. Do not share.')


def _booking_record(c, ref):
    """Fetch raw metadata for a specific reference (internal server use only)."""
    active = services.existing(c, ref, include_holds=True)
    svc = (active['service'] if active else
           ('Bed' if ref.startswith('VAN-') else 'Lab' if ref.startswith('LAB-')
            else 'Ambulance' if ref.startswith('TRIP-') else 'Doctor'))
    tbl = {'Bed': 'bookings', 'Doctor': 'appointments', 'Lab': 'labs', 'Ambulance': 'trips'}.get(svc)
    patient_name = ''
    mobile = (active or {}).get('mobile')
    if tbl:
        if svc == 'Doctor':
            prow = c.select('appointments', ['patient'], {'id': ref}).fetchone()
            crow = c.select('appointment_contacts', ['mobile'], {'id': ref}).fetchone()
            patient_name = str(prow[0]) if prow and prow[0] else ''
            mobile = mobile or (str(crow[0]) if crow and crow[0] else None)
        else:
            row = c.select(tbl, ['patient', 'mobile'], {'id': ref}).fetchone()
            if row:
                patient_name = str(row[0] or '')
                mobile = mobile or (str(row[1]) if row[1] else None)
    pay = c.select('desk_payments', ['amount', 'state', 'preference', 'notify_email'],
                   {'reference': ref}).fetchone()
    amount, pstate, pref, email = (pay if pay else (0, 'Unpaid', 'Reception', None))
    if not active and not pay and not patient_name:
        return None
    when_str = booking.display(active['original']) + ' IST' if active else 'not active'
    resource = active.get('resource') if active else 'released'
    status = 'Inactive'
    if active:
        row = c.select(tbl, ['status'], {'id':ref}).fetchone()
        status = row[0] if row else 'Inactive'
        if svc == 'Doctor':
            doctor = c.select('doctors', ['name'], {'id':resource}).fetchone()
            if doctor:
                resource = doctor[0]
    if pstate in ('Test paid', 'Paid'):
        pay_str = f'₹{amount} deposit verified'
    elif pref == 'Reception':
        pay_str = f'₹{amount} due at reception' if amount else 'Pay at reception'
    else:
        pay_str = f'₹{amount} payment {str(pstate).lower()}' if amount else str(pstate)
    return dict(
        reference=ref, service=svc, resource=resource, patient=patient_name,
        when=when_str, payment=pay_str, state=pstate,
        status=status,
        mobile=mobile, email=(email or '').strip().lower() or None,
    )


def _strip_private(item):
    return {k: v for k, v in item.items() if k not in ('mobile', 'email')}


def _fetch_for_verified(channel, contact, target_ref=None, question=''):
    q = (question or '').lower()
    want_bed = bool(re.search(r'\b(bed|room|stay|ward|icu)\b', q))
    want_doc = bool(re.search(r'\b(doctor|appointment|opd|physician|specialist)\b', q))
    want_pay = bool(re.search(r'\b(pay|payment|deposit|paid|receipt|bill|amount)\b', q))
    want_lab = bool(re.search(r'\b(lab|test|scan|mri|xray|x-ray|blood)\b', q))
    want_amb = bool(re.search(r'\b(ambulance|trip|pickup|ride)\b', q))
    specific = want_bed or want_doc or want_pay or want_lab or want_amb

    items = []
    seen = set()
    with care.connect(readonly=True) as c:
        if target_ref:
            rec = _booking_record(c, target_ref)
            if rec:
                match = (channel == 'email' and rec.get('email') == contact) or (channel == 'sms' and rec.get('mobile') == contact)
                if match:
                    items.append(_strip_private(rec))
            return items
        if channel == 'email':
            rows = c.select('desk_payments', ['reference', 'notify_email'], {'notify_email':contact}, order=[('_order', -1)]).fetchall()
            for ref, notify_email in rows:
                if ref in seen or not notify_email or notify_email.strip().lower() != contact:
                    continue
                seen.add(ref)
                rec = _booking_record(c, ref)
                if rec:
                    items.append(_strip_private(rec))
        else:
            for tbl, col in (('bookings', 'id'), ('labs', 'id'), ('trips', 'id')):
                for (ref,) in c.select(tbl, [col], {'mobile': contact}).fetchall():
                    if ref not in seen:
                        seen.add(ref)
                        rec = _booking_record(c, ref)
                        if rec:
                            items.append(_strip_private(rec))
            for (ref,) in c.select('appointment_contacts', ['id'], {'mobile': contact}).fetchall():
                if ref not in seen:
                    seen.add(ref)
                    rec = _booking_record(c, ref)
                    if rec:
                        items.append(_strip_private(rec))
    if specific:
        filtered = []
        for it in items:
            s = it['service']
            if (s == 'Bed' and (want_bed or want_pay)) or (s == 'Doctor' and (want_doc or want_pay)) or (s == 'Lab' and (want_lab or want_pay)) or (s == 'Ambulance' and (want_amb or want_pay)):
                filtered.append(it)
        if filtered:
            return filtered
    return items


def _format_summary(items, lang='en'):
    if not items:
        return (
            'Your contact is verified, but I did not find any matching bookings. '
            'Please check the registered email or phone number, or contact reception.'
            if lang == 'en'
            else 'आपका संपर्क सत्यापित है, लेकिन कोई मेल खाती बुकिंग नहीं मिली।'
        )
    parts = []
    for item in items[:5]:
        who = f" for {item['patient']}" if item.get('patient') else ''
        parts.append(f"{item['reference']}{who} ({item['service']} · {item['resource']}, {item['when']}, {item['status']}, {item['payment']})")
    more = f' (+{len(items)-5} more)' if len(items) > 5 else ''
    return (
        f"Verified. Here are your booking details: {'; '.join(parts)}{more}. "
        'You can ask anything else about your visit or say cancel followed by the booking ID.'
        if lang == 'en'
        else f"सत्यापित। आपकी बुकिंग: {'; '.join(parts)}{more}।"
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

    if state and state.get('step') in ('contact', 'confirm_email', 'otp') and _CANCEL_RE.match(clean):
        clear(sid)
        return booking.result('Booking lookup cancelled.' if en else 'बुकिंग जाँच रद्द की गई।')

    # Already verified
    if state and state.get('step') == 'verified':
        if re.search(r'\b(book a|new booking|schedule a|another booking)\b', clean):
            return None
        pending_cancel = state.get('pending_cancel')
        if pending_cancel:
            if payment_email.is_affirmative(clean):
                items = _fetch_for_verified(state['channel'], state['contact'], state.get('target_ref'))
                owned = any(item['reference'] == pending_cancel for item in items)
                with _lock:
                    state.pop('pending_cancel', None)
                if not owned:
                    return booking.result('That booking is not linked to your verified contact.', step='')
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
                refreshed = _fetch_for_verified(state['channel'], state['contact'], state.get('target_ref'))
                if cancelled:
                    return booking.result(f'Booking {pending_cancel} has been cancelled.', step='', verified=True, bookings=refreshed)
                return booking.result(f'Could not cancel {pending_cancel}. Please contact reception.', step='', verified=True, bookings=refreshed)
            with _lock:
                state.pop('pending_cancel', None)
            return booking.result('Cancellation stopped. Your booking is unchanged.', step='', verified=True)
        if re.search(r'\bcancel\b', clean):
            ref = services.reference(clean)
            items = _fetch_for_verified(state['channel'], state['contact'], state.get('target_ref'))
            if ref and any(item['reference'] == ref and item['status'] != 'Inactive' for item in items):
                with _lock:
                    state['pending_cancel'] = ref
                    state['expires'] = now + VERIFIED_TTL
                return booking.result(f'Are you sure you want to cancel booking {ref}? Say yes to confirm or no to keep it.',
                                      step='lookup-confirm', service='Lookup', verified=True, bookings=items)
        new_ref = services.reference(clean)
        if new_ref and state.get('target_ref') and new_ref != state['target_ref']:
            state = None
        elif _TRIGGER_RE.search(clean) or new_ref or re.search(r'\b(bed|doctor|appointment|payment|paid|deposit|lab|ambulance|when|time|status|details|receipt|patient|name)\b', clean):
            items = _fetch_for_verified(state['channel'], state['contact'], new_ref or state.get('target_ref'), question)
            return booking.result(_format_summary(items, lang), step='', verified=True,
                                  booking=items[0]['reference'] if items else None, bookings=items)
        else:
            return None

    # Starting a new lookup
    if not state:
        ref = _reference(clean) if requested(clean) or clean.startswith('req') else services.reference(clean)
        if not (_TRIGGER_RE.search(clean) or ref):
            return None
        state = {'step':'contact', 'expires':now + OTP_TTL}
        with _lock:
            _sessions[sid] = state

    step = state['step']
    if step in ('contact', 'confirm_email'):
        target_ref = state.get('target_ref')
        supplied_ref = _reference(clean)
        if supplied_ref:
            target_ref = supplied_ref
            if target_ref.startswith('REQ-'):
                with care.connect(readonly=True) as c:
                    row = c.select('booking_forms',['reference'],{'id':target_ref}).fetchone()
                    if row and row[0]:
                        target_ref = row[0]
            state['target_ref'] = target_ref
        confirmed = step == 'confirm_email' and payment_email.confirmed(clean)
        previous = state.pop('candidate', None)
        state['step'] = 'contact'
        email = previous if confirmed else booking_forms._extract_inline_email(question) or payment_email.address(question)
        mobile = None if email else _extract_mobile(question)
        if email and not confirmed:
            state.update(step='confirm_email',candidate=email)
            return booking.result(payment_email.confirm_prompt(email, lang),
                                  step='email-confirm', service='Lookup', emailPreview=email)
        if step == 'confirm_email' and not email and not mobile and not supplied_ref:
            return booking.result('Please spell your registered email again.' if en else 'अपना ईमेल दोबारा बताएं।',
                                  step='lookup-email', service='Lookup')
        if not email and not mobile and not supplied_ref:
            return booking.result(
                'Sure. What is your booking number or the 10-digit mobile number used to book? You can also give your registered email.'
                if en else 'अपना बुकिंग नंबर, पंजीकृत 10 अंकों का मोबाइल नंबर या ईमेल बताएं।',
                step='lookup-email', service='Lookup')
        channel = 'email' if email else 'sms'
        contact = email or mobile
        if target_ref:
            with care.connect(readonly=True) as c:
                rec = _booking_record(c, target_ref)
            if not email and not mobile and rec and rec.get('email') and payment_email.configured():
                # Prefer Email OTP when the caller provides only a booking ID and an email is on file
                channel = 'email'
                registered = rec.get('email')
            else:
                registered = (rec or {}).get('email' if email else 'mobile')
            if not registered or (contact and contact != registered):
                if not rec:
                    state.pop('target_ref',None)
                return booking.result(
                    'I could not verify those details. Check the booking number or provide the registered phone or email.'
                    if en else 'कृपया बुकिंग नंबर जाँचें या पंजीकृत मोबाइल नंबर या ईमेल बताएं।',
                    step='lookup-email', service='Lookup')
            contact = registered
        if channel == 'email' and not payment_email.configured():
            return booking.result('Email OTP is unavailable. Please provide your registered 10-digit mobile number instead.', step='lookup-email', service='Lookup')
        with _lock:
            for key in list(_recent):
                if _recent[key] <= now:
                    del _recent[key]
            key = _digest('contact',contact)
            if key in _recent:
                return booking.result(f'Please wait {_recent[key]-now} seconds, then give your booking number or contact again.', step='lookup-email', service='Lookup')
            _recent[key] = now + COOLDOWN
        code = str(100000 + secrets.randbelow(900000))
        try:
            if channel == 'email':
                _send_email_otp(contact, code, target_ref)
                masked = _mask_email(contact)
            else:
                _send_sms_otp(contact, code, target_ref)
                masked = (('the registered mobile' if en else 'पंजीकृत मोबाइल') if target_ref else _mask_mobile(contact))
        except Exception:
            with _lock:
                _recent.pop(key,None)
            return booking.result(
                f'Could not send OTP via { "email" if channel=="email" else "SMS" }. Try the other contact method or retry shortly.'
                if en else 'ओटीपी नहीं भेजा जा सका। कृपया दूसरा तरीका अपनाएं या थोड़ी देर में कोशिश करें।',
                step='lookup-email', service='Lookup',
            )
        with _lock:
            _sessions[sid] = {
                'step': 'otp', 'channel': channel, 'contact': contact,
                'target_ref': target_ref, 'code_hash': _digest(sid, code),
                'attempts': 0, 'last_sent': now, 'expires': now + OTP_TTL,
            }
        return booking.result(
            f'I have sent a 6-digit verification code to {masked}. You can say it out loud or type it.'
            if en else f'{masked} पर 6 अंकों का कोड भेजा गया है। इसे बोलें या टाइप करें।',
            step='lookup-otp', service='Lookup', emailPreview=masked if channel == 'email' else '',
        )

    # Step 2: Verify spoken or typed OTP
    if step == 'otp':
        if re.search(r'\b(resend|send again|new code)\b', clean):
            if now - state.get('last_sent', 0) < COOLDOWN:
                wait_s = max(1, COOLDOWN - (now - state.get('last_sent', 0)))
                return booking.result(f'Please wait {wait_s} seconds before requesting a new code.', step='lookup-otp', service='Lookup')
            code = str(100000 + secrets.randbelow(900000))
            try:
                if state['channel'] == 'email':
                    _send_email_otp(state['contact'], code, state.get('target_ref'))
                else:
                    _send_sms_otp(state['contact'], code, state.get('target_ref'))
            except Exception:
                return booking.result('Could not resend the code right now. Please try again shortly.', step='lookup-otp', service='Lookup')
            with _lock:
                state.update(code_hash=_digest(sid, code), attempts=0, last_sent=now, expires=now + OTP_TTL)
            return booking.result('A new 6-digit code has been sent. Say or type it.', step='lookup-otp', service='Lookup')
        digits = delivery.spoken_digits(question)
        if len(digits) != 6:
            return booking.result('Please say or type the 6-digit verification code, or say resend.', step='lookup-otp', service='Lookup')
        attempts = state.get('attempts', 0) + 1
        if not hmac.compare_digest(_digest(sid, digits), state.get('code_hash', '')):
            if attempts >= MAX_ATTEMPTS:
                clear(sid)
                return booking.result('Too many incorrect attempts. Please start the booking lookup again.')
            with _lock:
                state['attempts'] = attempts
            return booking.result(f'That code did not match ({MAX_ATTEMPTS - attempts} tries left). Please try again or say resend.',
                                  step='lookup-otp', service='Lookup')
        with _lock:
            _sessions[sid] = {
                'step': 'verified', 'channel': state['channel'], 'contact': state['contact'],
                'target_ref': state.get('target_ref'), 'expires': now + VERIFIED_TTL,
            }
        items = _fetch_for_verified(state['channel'], state['contact'], state.get('target_ref'))
        return booking.result(_format_summary(items, lang), step='', verified=True,
                              booking=items[0]['reference'] if items else None, bookings=items)

    return None
