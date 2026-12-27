"""Shared cancellation action for in-progress patient requests.

Confirmed bookings still use the existing verified management workflow.
"""
import re
import sys
import time

_CANCEL = re.compile(
    r'^(?:(?:okay|ok|actually|please|yes|now)[, ]+)*'
    r'(?:(?:can|could|would) you (?:please )?|i (?:want|would like) to )?'
    r'(?:cancel|stop|abort|never\s*mind|forget|exit)'
    r'(?: (?:it|that|this|my|the|current|active|ongoing|a|an))*'
    r'(?: (?:booking|reservation|appointment|request|form|lookup|process))?'
    r'(?: (?:now|please|thanks|thank you))*$'
)


def is_cancellation(text):
    value = ' '.join(str(text or '').lower().strip(' .!?।,').split())
    return bool(_CANCEL.fullmatch(value) or value in (
        'रद्द', 'रद्द करो', 'इसे रद्द करो', 'बुकिंग रद्द करो',
        'cancel karo', 'cancel kar do', 'isko cancel karo',
        'ರದ್ದು', 'ರದ್ದು ಮಾಡಿ', 'ಇದನ್ನು ರದ್ದು ಮಾಡಿ',
    ))


def cancel_request(sid, question, *, interpreted=False, fallback_to_management=False):
    """Cancel only session-owned drafts, never an unverified confirmed booking."""
    if not sid or not (interpreted or is_cancellation(question)):
        return None
    if interpreted and re.search(
            r"\b(don't|dont|do not|not|never|policy|policies|fee|fees|how|when|pain|bleeding|symptoms)\b|^can i\b",
            question, re.I) and not is_cancellation(question):
        return None
    # A reference targets a specific reservation, not the current draft.
    if re.search(r'\b(?:VAN|LAB|TRIP|REQ|A)\s*-?\s*\d+', question, re.I):
        return None
    import booking
    import care
    # These optional workflows own in-memory sessions only after being loaded.
    # Do not load mail/payment providers just to stop a basic bed request.
    booking_forms = sys.modules.get('booking_forms')
    email_lookup = sys.modules.get('email_lookup')
    payment_email = sys.modules.get('payment_email')
    front_call = sys.modules.get('front_call')
    desk = sys.modules.get('desk')
    form_active = bool(booking_forms and booking_forms.is_active(sid))
    lookup_active = bool(email_lookup and email_lookup.is_active(sid))
    owner = desk.token(sid) if desk else None
    email_active = directory_active = False
    if payment_email and owner:
        with payment_email.lock:
            pending = payment_email.pending.get(owner)
            email_active = bool(pending and pending[2] > time.monotonic())
    if front_call:
        with front_call.lock:
            directory_active = sid in front_call.calls

    def cancel_draft(c):
        row = c.select('booking_calls', ['state'], {'session': sid}).fetchone()
        holds = c.select('bookings', ['1'], {'session': sid, 'status': 'On Hold'}).fetchone()
        if not row and not holds:
            return False
        booking.cancel(c, sid)
        if c.select('booking_calls', ['1'], {'session': sid}).fetchone():
            raise RuntimeError('Booking draft was not removed')
        if c.select('bookings', ['1'], {'session': sid, 'status': 'On Hold'}).fetchone():
            raise RuntimeError('Booking hold was not released')
        return True

    # Commit the database action before acknowledging success or clearing context.
    try:
        draft_cancelled = care.transact(cancel_draft)
    except Exception:
        import logging
        logging.exception('Could not cancel the active patient request')
        return booking.result('I could not cancel your request; please retry or contact reception.',
                              cancellationFailed=True)
    if draft_cancelled or form_active or lookup_active or directory_active:
        if booking_forms:
            booking_forms.clear(sid)
        if email_lookup:
            email_lookup.clear(sid)
        if payment_email and owner:
            payment_email.clear(owner)
        if front_call:
            front_call.end(sid)
        return booking.result('Your current request is cancelled.', step='', service='',
                              holdUntil=0, cancelled=True)
    if email_active:
        payment_email.clear(owner)
        return booking.result('Email request cancelled; your booking is unchanged.',
                              step='', service='', holdUntil=0, cancelled=True,
                              cancellationScope='email')
    # A verified patient can choose a confirmed booking, with confirmation.
    managed = email_lookup.route(sid, 'cancel booking') if email_lookup else None
    if managed:
        return managed
    if fallback_to_management:
        return None
    return booking.result('No active request; what is the booking ID you want to cancel?',
                          step='', service='', holdUntil=0)
