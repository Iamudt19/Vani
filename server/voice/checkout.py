"""Server-priced Razorpay checkout, signed webhooks and durable reconciliation.

Existing service reservations block availability while an online deposit hold is
active. Payment state is an overlay, preserving existing hospital records. A
late captured payment enters manual review and never allocates another slot.
"""
import hashlib
import hmac
import json
import os
import re
import threading
import time
import uuid

import razorpay
import booking
import care
import delivery
import durable_jobs
import services
from server.tools.razorpay_checkout import (create_razorpay_order, verify_razorpay_signature,
                                           RazorpayAuthError, RazorpayAPIError)

locks = [threading.RLock() for _ in range(64)]


def setup(c):
    if not c.is_mongo:
        c.execute('CREATE TABLE IF NOT EXISTS booking_forms(id TEXT PRIMARY KEY,token TEXT,service TEXT,email TEXT,payload TEXT,reference TEXT,state TEXT,created INTEGER,expires INTEGER)')
        fields = {row[1] for row in c.execute('PRAGMA table_info(desk_payments)')}
        for key in ('link_id', 'link_url', 'payment_id', 'paid_at', 'sms_id', 'link_ref',
                    'sent_at', 'preference', 'notify_email', 'receipt', 'survey_opt_in',
                    'feedback', 'booking_state', 'hold_until', 'provider_request',
                    'lease_until', 'last_error', 'mode'):
            if key not in fields:
                kind = 'INTEGER' if key in ('hold_until', 'lease_until') else 'TEXT'
                c.execute(f'ALTER TABLE desk_payments ADD COLUMN {key} {kind}')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS payment_id_unique ON desk_payments(payment_id)')
    durable_jobs.setup(c)


def mode():
    return os.getenv('RAZORPAY_MODE', 'test').strip().lower()


def enabled():
    chosen = mode()
    return (chosen in ('test', 'live') and
            os.getenv('RAZORPAY_KEY_ID', '').startswith('rzp_'+chosen+'_') and
            bool(os.getenv('RAZORPAY_KEY_SECRET')))


def client():
    if not enabled():
        raise RazorpayAuthError('Razorpay is not configured for the selected payment mode.')
    return razorpay.Client(auth=(os.environ['RAZORPAY_KEY_ID'], os.environ['RAZORPAY_KEY_SECRET']))


def get(c, ref, owner):
    row = c.select('desk_payments', where={'reference': ref, 'token': owner})
    item = row.fetchone()
    if not item:
        raise ValueError('Payment not found')
    return dict(zip([k[0] for k in row.description], item))


def prepare(c, owner, ref, active, result):
    if not active:
        c.update('desk_payments', {'state': 'Cancelled', 'booking_state': 'cancelled'},
                 {'reference': ref, 'state': 'Pending', 'link_id': None})
        return
    table, amount = {'Doctor': ('appointment_contacts', 'fee'), 'Lab': ('labs', 'fee'),
                     'Ambulance': ('trips', 'fee'), 'Bed': ('bookings', 'total')}[active['service']]
    fee = c.select(table, [amount], {'id': ref}).fetchone()
    if not fee or fee[0] < 1 or active.get('status') == 'Pending approval':
        return
    # Do not transfer ownership of another caller's existing payment record.
    existing = c.select('desk_payments', ['token'], {'reference': ref}).fetchone()
    if existing and existing[0] != owner:
        return
    c.insert('desk_payments', dict(reference=ref, token=owner, amount=min(fee[0], 500),
             state='Pending', booking_state='pay_at_counter', mode=mode()), ignore=True)
    p = get(c, ref, owner)
    if p['state'] == 'Pending':
        result.update(razorpay=enabled(), deposit=p['amount'],
                      bookingState=p.get('booking_state') or 'pay_at_counter', paid=False)


def status(p):
    state = p['state']
    paid = state in ('Test paid', 'Paid') and bool(p.get('payment_id') and p.get('paid_at'))
    if paid:
        message = (f"Your test deposit of {p['amount']} rupees has been verified."
                   if state == 'Test paid' else f"Your deposit of {p['amount']} rupees has been verified.")
    elif state == 'Pending':
        message = ('Payment is pending. You chose to pay at reception.'
                   if p.get('preference') == 'Reception' else 'Payment is pending.')
    elif state == 'Simulated':
        message = 'Demo only. No payment was collected.'
    elif state.startswith('Review'):
        message = 'Payment requires reception review. No new slot was allocated; contact reception for reconciliation or refund.'
    elif state == 'Expired':
        message = 'The online payment hold expired. The reservation was released; book a new available slot or contact reception.'
    else:
        message = 'Payment has not been verified. Please check with reception.'
    return dict(reference=p['reference'], state=state, paid=paid, message=message,
                amount=p['amount'], preference=p.get('preference'),
                booking_state=p.get('booking_state') or ('confirmed' if paid else 'pay_at_counter'),
                hold_until=p.get('hold_until'), mode=p.get('mode') or 'test')


def transition_hold(c,ref,target):
    table=('bookings' if ref.startswith('VAN-') else 'trips' if ref.startswith('TRIP-')
           else 'labs' if ref.startswith('LAB-') else 'appointments')
    if target=='Confirmed' and table=='bookings':target='Reserved'
    return c.update(table,{'status':target},{'id':ref,'status':'Awaiting payment'}).rowcount


def _cancel_reservation(c, ref):
    if transition_hold(c,ref,'Expired'):return
    old = services.existing(c, ref, include_holds=True)
    if old:
        services.apply(c, dict(old, key=ref, action='cancel'))


def expire_hold(ref):
    def expire(c):
        row = c.select('desk_payments', ['token'], {'reference': ref}).fetchone()
        if not row:
            return None
        p = get(c, ref, row[0])
        if (p['state'] not in ('Pending', 'Payment failed') or not p.get('hold_until')
                or int(p['hold_until']) > int(time.time()) or p.get('booking_state') == 'pay_at_counter'):
            return None
        _cancel_reservation(c, ref)
        c.update('desk_payments', {'state': 'Expired', 'booking_state': 'expired'},
                 {'reference': ref, 'state': p['state']})
        return p.get('link_id') or ''
    expired_link = care.transact(expire)
    if expired_link is None:
        return False
    if expired_link and enabled():
        try:
            client().payment_link.cancel(expired_link, timeout=8)
        except Exception:
            pass  # Best-effort cleanup so expired holds don't exhaust Razorpay's 30-link test cap.
    return True


def _finalize(p, payment):
    """Only verified provider data enters this pure, retryable DB callback."""
    def save(c):
        current = get(c, p['reference'], p['token'])
        if current.get('payment_id') and current['payment_id'] != payment['id']:
            raise ValueError('A different payment is already associated')
        if current['state'] in ('Test paid', 'Paid') or current['state'].startswith('Review'):
            return status(current)
        active = services.existing(c, p['reference'], include_holds=True)
        expired = (current.get('hold_until') and int(current['hold_until']) <= int(time.time())
                   and current.get('booking_state') != 'pay_at_counter')
        review = not active or expired or current.get('booking_state') in ('expired', 'cancelled')
        if expired:
            _cancel_reservation(c, p['reference'])
        if not review:
            transition_hold(c,p['reference'],'Confirmed')
        state = ('Review expired hold' if expired else 'Review cancelled booking') if review else (
            'Paid' if current.get('mode') == 'live' else 'Test paid')
        c.update('desk_payments', dict(state=state,
                 booking_state='payment_review' if review else 'confirmed',
                 payment_id=payment['id'], paid_at=int(time.time()),
                 order_id=payment.get('order_id'), last_error=None),
                 {'reference': p['reference'], 'token': p['token']})
        import notifications
        notifications.enqueue_due(c)
        return status(get(c, p['reference'], p['token']))
    return care.transact(save)


def _refund_review(p, payment):
    def save(c):
        current = get(c, p['reference'], p['token'])
        if current.get('payment_id') and current['payment_id'] != payment['id']:
            raise ValueError('Refund payment differs from checkout')
        c.update('desk_payments', dict(state='Review refund', booking_state='payment_review',
                 payment_id=payment['id'], order_id=payment.get('order_id')),
                 {'reference': p['reference'], 'token': p['token']})
        return status(get(c, p['reference'], p['token']))
    return care.transact(save, guards=[])


def reconcile(p, payment_id=None):
    if p['state'] in ('Test paid', 'Paid') or not (p.get('link_id') or p.get('order_id')):
        return status(p)
    if (p.get('mode') or 'test') != mode():
        raise RazorpayAuthError('Payment mode differs from the original checkout.')
    api = client()
    amount = int(p['amount'])*100
    if p.get('link_id'):
        link = api.payment_link.fetch(p['link_id'], timeout=8)
        if (link['id'] != p['link_id'] or link['amount'] != amount or link['currency'] != 'INR'
                or link['reference_id'] != p['link_ref']):
            raise ValueError('Payment link does not match stored checkout')
        if link['status'] in ('expired', 'cancelled'):
            # Reservation cancellation is handled atomically by the durable hold job.
            expire_hold(p['reference'])
            with care.connect(readonly=True) as c:
                return status(get(c, p['reference'], p['token']))
        if link['status'] != 'paid' or link.get('amount_paid') != amount:
            return status(p)
        payments = [x.get('payment_id') or x.get('id') for x in link.get('payments') or []
                    if x.get('amount', amount) == amount and x.get('status', 'captured') == 'captured']
        if payment_id and payment_id not in payments:
            raise ValueError('Payment does not belong to stored link')
        payment_id = payment_id or next(iter(payments), None)
    elif not payment_id:
        items = api.order.payments(p['order_id'], timeout=8)['items']
        payment_id = next((x['id'] for x in items if x['status'] == 'captured'), None)
    if not payment_id:
        return status(p)
    payment = api.payment.fetch(payment_id, timeout=8)
    if (payment['id'] != payment_id or payment['amount'] != amount or payment['currency'] != 'INR'
            or (p.get('order_id') and payment.get('order_id') != p['order_id'])):
        raise ValueError('Payment amount, currency or order does not match')
    if payment.get('amount_refunded', 0):
        return _refund_review(p, payment)
    if payment['status'] != 'captured' or payment.get('captured') is not True:
        return status(p)
    return _finalize(p, payment)


def _claim_creation(owner, ref, channel):
    key = uuid.uuid4().hex
    def claim(c):
        p = get(c, ref, owner)
        active = services.existing(c, ref, include_holds=True)
        if not active or p['state'] != 'Pending':
            raise ValueError('No active reservation')
        if (p.get('mode') or 'test') != mode():
            raise ValueError('Payment mode changed')
        if channel == 'link' and p.get('order_id') or channel == 'order' and p.get('link_id'):
            raise ValueError('A different checkout channel already exists')
        if p.get('link_id') or p.get('order_id'):
            return p, None
        if p.get('provider_request'):
            # An API timeout may mean the provider created it. Never blindly retry.
            raise ValueError('Checkout creation outcome needs reception reconciliation')
        if active['service'] != 'Bed' and active['original'] <= booking.stamp():
            raise ValueError('Reservation has already started')
        # Razorpay rejects links expiring less than 15 minutes in the future;
        # leave a minute for transit/clock skew even when explicitly shortened.
        ttl = max(960, min(3600, int(os.getenv('PAYMENT_HOLD_SECONDS', '1800'))))
        now = int(time.time())
        deadline = min(now+ttl, int(p.get('hold_until') or now+ttl))
        if active['service'] != 'Bed':
            # Release before the service starts, while the supported cancellation
            # rules still permit it. Near-term visits can use pay at counter.
            latest = int(active['original'])-60
            minimum = 960 if channel == 'link' else 30
            if latest-now < minimum:
                raise ValueError('This service starts too soon for an online hold. Please pay at reception.')
            deadline = min(deadline, latest)
        if channel=='link' and deadline-now<901:
            raise ValueError('Insufficient time for a payment link')
        c.update('desk_payments', dict(provider_request=key, lease_until=int(time.time())+30,
                 booking_state='held', hold_until=deadline),
                 {'reference': ref, 'token': owner, 'provider_request': None})
        durable_jobs.enqueue(c, 'expire_hold', f'{ref}:{deadline}', dict(reference=ref), deadline)
        p.update(provider_request=key, hold_until=deadline)
        return p, key
    # Participating booking mutations still share the legacy reservation guard.
    # Keep it for this availability read + hold transition until all resource
    # writers use the same narrower guards. Provider I/O occurs after commit.
    return care.transact(claim,timeout=15,max_attempts=15)


def _cancel_stale_test_links():
    """Cancel expired/inactive Razorpay Test Mode payment links so the 30-link cap doesn't wedge bookings."""
    if mode() != 'test' or not enabled():
        return 0
    import logging
    now_ts = int(time.time())
    cancelled = 0
    try:
        api = client()
        resp = api.payment_link.all({'count': 50}, timeout=8)
        items = resp.get('payment_links') or []
        with care.connect(readonly=True) as c:
            active_refs = {
                r[0] for r in c.select('desk_payments', ['link_ref'], {
                    'state': 'Pending', 'hold_until': {'$gt': now_ts},
                }) if r[0]
            }
        # First pass: expired or orphaned created links; leave active unexpired holds alone.
        stale = [
            x for x in items
            if x.get('status') == 'created' and x.get('id')
            and ((x.get('expire_by') and int(x['expire_by']) <= now_ts)
                 or (x.get('reference_id') not in active_refs))
        ]
        # Sort oldest first and cancel up to 10 to immediately free room.
        stale.sort(key=lambda x: int(x.get('created_at') or 0))
        for item in stale[:10]:
            try:
                api.payment_link.cancel(item['id'], timeout=8)
                cancelled += 1
            except Exception:
                pass
        if cancelled:
            logging.info('Cancelled %d stale Razorpay test payment links', cancelled)
    except Exception as exc:
        logging.warning('Stale test link cleanup skipped (%s)', type(exc).__name__)
    return cancelled


def _create(owner, ref, channel):
    if not enabled():
        raise RazorpayAuthError('Razorpay is not configured.')
    p, key = _claim_creation(owner, ref, channel)
    if not key:
        return p
    try:
        amount = int(p['amount'])*100
        if channel == 'order':
            result = create_razorpay_order(amount_paise=amount, receipt=ref+'-'+key[:12])
            if result['amount'] != amount or result['currency'] != 'INR':
                raise RazorpayAPIError('Provider order does not match checkout')
            values = dict(order_id=result['order_id'])
        else:
            payload = dict(amount=amount, currency='INR',
                reference_id=key, description='Vani '+mode()+' deposit', expire_by=p['hold_until'],
                notify=dict(sms=False, email=False), accept_partial=False)
            try:
                link = client().payment_link.create(payload, timeout=8)
                if not re.fullmatch(r'https://(?:[a-zA-Z0-9-]+\.)*(?:rzp\.io|rzp\.co|razorpay\.com)/[^\s]+', link['short_url']):
                    raise RazorpayAPIError('Provider payment URL invalid')
                values = dict(link_id=link['id'], link_url=link['short_url'], link_ref=key)
            except Exception as first_err:
                if mode() == 'test' and 'test mode limit' in str(first_err).lower():
                    if _cancel_stale_test_links() > 0:
                        link = client().payment_link.create(payload, timeout=8)
                        if not re.fullmatch(r'https://(?:[a-zA-Z0-9-]+\.)*(?:rzp\.io|rzp\.co|razorpay\.com)/[^\s]+', link['short_url']):
                            raise RazorpayAPIError('Provider payment URL invalid')
                        values = dict(link_id=link['id'], link_url=link['short_url'], link_ref=key)
                    else:
                        # Test account hit lifetime 30-link cap — fall back seamlessly to
                        # Razorpay Orders API on our hosted /pay page (no 30-link limit!).
                        import logging
                        result = create_razorpay_order(amount_paise=amount, receipt=ref+'-'+key[:12])
                        if result['amount'] != amount or result['currency'] != 'INR':
                            raise RazorpayAPIError('Provider order does not match checkout')
                        pay_url = hosted_pay_url(ref, owner, p['hold_until'])
                        logging.warning('Razorpay payment_link test limit hit ref=%s — using hosted /pay Order %s',
                                        ref, result['order_id'])
                        values = dict(order_id=result['order_id'], link_url=pay_url, link_ref=key)
                else:
                    raise
        values.update(booking_state='awaiting_payment', lease_until=0, last_error=None)
        care.transact(lambda c: c.update('desk_payments', values,
                      {'reference': ref, 'token': owner, 'provider_request': key}), guards=[])
        p.update(values)
        return p
    except Exception as error:
        import logging
        logging.warning('Razorpay %s create failed ref=%s cause=%s msg=%s',
                        channel, ref, type(error).__name__, str(error)[:200])
        care.transact(lambda c: c.update('desk_payments',
            {'last_error': 'provider_outcome_unknown', 'lease_until': 0},
            {'reference': ref, 'token': owner, 'provider_request': key}), guards=[])
        raise


def recover_form_link(p):
    key=p['provider_request']
    if p['mode']!=mode() or p['hold_until']<=time.time() or p.get('order_id'):
        raise ValueError('Checkout cannot be recovered')
    response=client().payment_link.all({'reference_id':key},timeout=8)
    links=[x for x in response.get('payment_links',[]) if x.get('reference_id')==key]
    if len(links)==0:
        # Provider confirmed no payment link exists for this reference_id:
        # release the stuck lock so the next retry can create a fresh link cleanly.
        care.transact(lambda c:c.update('desk_payments',
            dict(provider_request=None,lease_until=0,last_error=None),
            dict(reference=p['reference'],token=p['token'],provider_request=key,link_id=None,state='Pending')),guards=[])
        return False
    if len(links)!=1:
        raise ValueError('No unique matching payment link')
    link=links[0]
    if (link.get('currency')!='INR' or link.get('amount')!=100*p['amount']
            or link.get('status')!='created' or link.get('expire_by')!=p['hold_until']
            or not re.fullmatch(r'https://(?:[a-zA-Z0-9-]+\.)*(?:rzp\.io|rzp\.co|razorpay\.com)/[^\s]+',link.get('short_url',''))):
        raise ValueError('Provider link does not match reservation')
    care.transact(lambda c:c.update('desk_payments',
        dict(link_id=link['id'],link_url=link['short_url'],link_ref=key,booking_state='awaiting_payment',lease_until=0,last_error=None),
        dict(reference=p['reference'],token=p['token'],provider_request=key,link_id=None,state='Pending')),guards=[])
    return True


def services_confirmed(ref):
    with care.connect(readonly=True) as c:
        return bool(services.existing(c,ref))


def request(owner, data):
    action, ref = data['action'], data['reference']
    if not isinstance(ref, str) or not owner:
        raise ValueError('Invalid checkout')
    with locks[hash(ref) % len(locks)]:
        with care.connect(readonly=True) as c:
            p = get(c, ref, owner)
            active = services.existing(c, ref, include_holds=True)
        if action == 'status':
            return reconcile(p)
        amount = int(p['amount'])*100
        if amount < 100 or type(data.get('amount', amount)) is not int or data.get('amount', amount) != amount or data.get('currency', 'INR') != 'INR':
            raise ValueError('Amount must match server checkout')
        if action == 'verify':
            order, pid, sig = (data[k] for k in ('razorpay_order_id', 'razorpay_payment_id', 'razorpay_signature'))
            if (not all(isinstance(x, str) and x.isascii() for x in (order, pid, sig))
                    or not order or order != p['order_id'] or p['link_id']
                    or not re.fullmatch(r'pay_[a-zA-Z0-9]+', pid)
                    or not verify_razorpay_signature(razorpay_order_id=p['order_id'],
                        razorpay_payment_id=pid, razorpay_signature=sig)
                    or (p['payment_id'] and p['payment_id'] != pid)):
                raise ValueError('Invalid payment signature')
            return reconcile(p, pid)
        if not active or p['state'] != 'Pending':
            raise ValueError('Reservation is no longer payable')
        if action == 'counter':
            if p.get('booking_state') in ('held','awaiting_payment') and not services_confirmed(ref):
                raise ValueError('Online checkout already started')
            # Never claim a provider payment was made by this choice.
            care.transact(lambda c: c.update('desk_payments',
                {'preference': 'Reception', 'booking_state': 'pay_at_counter', 'hold_until': None},
                {'reference': ref, 'token': owner, 'state': 'Pending'}), guards=[])
            with care.connect(readonly=True) as c:
                return status(get(c, ref, owner))
        if action == 'sandbox' and not (p['order_id'] or p['link_id']):
            care.transact(lambda c: c.update('desk_payments', {'state': 'Simulated'},
                {'reference': ref, 'token': owner, 'state': 'Pending'}), guards=[])
            return dict(message='Simulated · No real payment taken.', state='Simulated')
        if action == 'order':
            if (p.get('hold_until') and int(p['hold_until']) <= int(time.time())
                    and p.get('booking_state') != 'pay_at_counter'):
                expire_hold(ref)
                raise ValueError('The payment hold expired; choose a new available slot.')
            p = _create(owner, ref, 'order')
            return dict(key=os.environ['RAZORPAY_KEY_ID'], order_id=p['order_id'], amount=amount,
                        currency='INR', hold_until=p['hold_until'], booking_state=p.get('booking_state') or 'pay_at_counter')
        if action == 'link':
            if (p.get('hold_until') and int(p['hold_until']) <= int(time.time())
                    and p.get('booking_state') != 'pay_at_counter'):
                expire_hold(ref)
                raise ValueError('The payment hold expired; choose a new available slot.')
            p = _create(owner, ref, 'link')
            return dict(link=p['link_url'], amount=p['amount'], reference=ref,
                        hold_until=p['hold_until'], booking_state=p.get('booking_state') or 'pay_at_counter', mode=p.get('mode') or 'test')
        raise ValueError('Unknown payment action')


def deliver_link(owner, ref, deliver, sid=None, *, contact=None):
    """Legacy local UI sends immediately after committing a durable delivery job."""
    import notifications
    with locks[hash(ref) % len(locks)]:
        with care.connect(readonly=True) as c:
            p = get(c, ref, owner)
            active = services.existing(c, ref, include_holds=True)
            if (not active or (sid and not delivery.verified(c, sid, active['mobile']))
                    or p['order_id'] or p['state'] != 'Pending'
                    or time.time()-int(p['sent_at'] or 0) < 60):
                raise ValueError('Link delivery unavailable')
        link = request(owner, dict(action='link', reference=ref))
        def queue(c):
            if contact:
                c.update('desk_payments', contact, {'reference': ref, 'token': owner})
            c.update('desk_payments', {'sent_at': int(time.time())}, {'reference': ref, 'token': owner})
            channel = (contact or {}).get('preference') or ('SMS' if sid else 'Email')
            return notifications.queue_link(c, ref, owner, channel,
                (contact or {}).get('notify_email') if channel == 'Email' else active['mobile'],
                key=uuid.uuid4().hex)
        identity = care.transact(queue, guards=[])
        # Callback preserves existing caller wording; worker uses durable payload after failure.
        if deliver and (contact or not sid):
            sent = durable_jobs.run_specific(identity, lambda job: deliver(link['amount'], link['link']))
        else:
            sent = durable_jobs.run_specific(identity)
        return dict(deliveryState='sent' if sent else 'queued', job=identity,
                    link=link['link'], amount=link['amount'])


def link_sms(owner, sid, ref):
    if not sid:
        raise ValueError('Verified session required')
    deliver_link(owner, ref, None, sid)


def webhook(raw_body, signature, event_id=None):
    """Authenticate exact bytes before parsing; defer network I/O to worker."""
    secret = os.getenv('RAZORPAY_WEBHOOK_SECRET', '')
    if not secret:
        raise RazorpayAuthError('Payment webhook is not configured.')
    if not isinstance(raw_body, bytes) or len(raw_body) > 65536:
        raise ValueError('Invalid webhook body')
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    if not isinstance(signature, str) or not hmac.compare_digest(expected, signature):
        raise PermissionError('Invalid webhook signature')
    event = json.loads(raw_body)
    if not isinstance(event, dict) or not isinstance(event.get('event'), str):
        raise ValueError('Invalid webhook event')
    if event['event'] not in ('payment.captured', 'order.paid', 'payment_link.paid',
                              'payment.failed', 'refund.created', 'refund.processed'):
        return dict(accepted=True, ignored=True)
    payload = event.get('payload')
    if not isinstance(payload, dict):
        raise ValueError('Invalid webhook payload')
    def entity(name):
        item = payload.get(name, {})
        if not isinstance(item, dict):
            raise ValueError('Invalid webhook entity')
        return item.get('entity', {})
    payment, link, order, refund = (entity(name) for name in ('payment', 'payment_link', 'order', 'refund'))
    if not all(isinstance(item, dict) for item in (payment, link, order, refund)):
        raise ValueError('Invalid webhook entity')
    data = dict(event=event['event'], payment_id=payment.get('id') or refund.get('payment_id'),
                order_id=payment.get('order_id') or order.get('id'), link_id=link.get('id'))
    for field in ('payment_id', 'order_id', 'link_id'):
        if data[field] is not None and (not isinstance(data[field], str) or len(data[field]) > 128):
            raise ValueError('Invalid provider identifier')
    if not any(data[field] for field in ('payment_id', 'order_id', 'link_id')):
        raise ValueError('Webhook lacks payment identifiers')
    key = hashlib.sha256(raw_body).hexdigest()
    # Signed content hash is the idempotency key; headers are not signature-protected.
    care.transact(lambda c: durable_jobs.enqueue(c, 'payment_event', key, data), guards=[])
    return dict(accepted=True)


def process_event(data):
    filters = [{field: data[field]} for field in ('payment_id', 'order_id', 'link_id') if data.get(field)]
    with care.connect(readonly=True) as c:
        rows = c.select('desk_payments', where={'$or': filters}).fetchall()
    import storage
    if not rows:
        # May race the provider creation response. Retry rather than lose the event.
        raise ValueError('Webhook checkout has not been recorded')
    if len(rows) != 1:
        raise ValueError('Ambiguous checkout association')
    p = dict(zip(storage.SCHEMA['desk_payments'], rows[0]))
    if (p.get('mode') or 'test') != mode():
        raise RazorpayAuthError('Payment mode differs from the original checkout.')
    if data['event'].startswith('refund.'):
        payment = client().payment.fetch(data['payment_id'], timeout=8)
        if (payment.get('id') != data['payment_id'] or payment.get('amount') != int(p['amount'])*100
                or payment.get('currency') != 'INR'
                or (p.get('payment_id') and payment['id'] != p['payment_id'])
                or (p.get('order_id') and payment.get('order_id') != p['order_id'])):
            raise ValueError('Refund association invalid')
        if payment.get('amount_refunded', 0) <= 0:
            return
        _refund_review(p, payment)
        return
    if data['event'] == 'payment.failed':
        if p['state'] in ('Test paid', 'Paid'):
            return  # stale failed event cannot undo a verified captured payment
        payment = client().payment.fetch(data['payment_id'], timeout=8)
        if (payment.get('id') != data['payment_id'] or payment.get('order_id') != p.get('order_id')
                or payment.get('amount') != int(p['amount'])*100 or payment.get('currency') != 'INR'):
            raise ValueError('Failed payment association invalid')
        if payment.get('status') == 'failed':
            care.transact(lambda c: c.update('desk_payments',
                {'state': 'Payment failed', 'booking_state': 'payment_failed'},
                {'reference': p['reference'], 'state': 'Pending'}), guards=[])
        else:
            reconcile(p, data.get('payment_id'))
        return
    reconcile(p, data.get('payment_id'))


def _pay_secret():
    raw = os.getenv('VANI_SESSION_SECRET') or os.getenv('RAZORPAY_KEY_SECRET') or ''
    return raw.encode() if raw else b'vani-pay-dev-secret'


def _pay_base_origin():
    return (os.getenv('VANI_ALLOWED_ORIGINS', 'https://vani-sepia-five.vercel.app')
            .split(',')[0].strip().rstrip('/'))


def issue_pay_token(ref, owner, expires):
    import base64, hashlib, hmac
    body = json.dumps({'r': ref, 'o': owner, 'e': int(expires)}, separators=(',', ':')).encode()
    b64 = base64.urlsafe_b64encode(body).decode('ascii').rstrip('=')
    sig = hmac.new(_pay_secret(), b64.encode('ascii'), hashlib.sha256).hexdigest()[:32]
    return f'{b64}.{sig}'


def verify_pay_token(token):
    import base64, hashlib, hmac
    if not isinstance(token, str) or '.' not in token or len(token) > 600:
        return None
    b64, sig = token.rsplit('.', 1)
    expected = hmac.new(_pay_secret(), b64.encode('ascii'), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        pad = '=' * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(b64 + pad).decode('utf-8'))
        if int(data.get('e') or 0) <= int(time.time()):
            return None
        return str(data['r']), str(data['o'])
    except Exception:
        return None


def hosted_pay_url(ref, owner, expires):
    # Give the signed link a small buffer so the page can still show "Expired" / "Paid" status cleanly.
    tok = issue_pay_token(ref, owner, max(int(expires or 0), int(time.time())) + 86400)
    return f'{_pay_base_origin()}/pay?token={tok}'


def load_pay_page(token):
    parsed = verify_pay_token(token)
    if not parsed:
        return {'ok': False, 'error': 'This payment link is invalid or expired.'}
    ref, owner = parsed
    with care.connect(readonly=True) as c:
        try:
            p = get(c, ref, owner)
        except ValueError:
            return {'ok': False, 'error': 'Payment record not found.'}
        active = services.existing(c, ref, include_holds=True)
        detail = active['resource'] if active else ref
        if active and active['service'] == 'Doctor':
            doc = c.select('doctors', ['name', 'specialty'], {'id': detail}).fetchone()
            if doc:
                detail = f'Dr. {doc[0]} ({doc[1]})'
        when_ist = booking.display(active['original']) + ' IST' if active else ''
        svc = active['service'] if active else 'Booking'
    st = status(p)
    paid = bool(st.get('paid'))
    expired = bool(not paid and p.get('hold_until') and int(p['hold_until']) <= int(time.time()))
    email = p.get('notify_email') or ''
    masked = ''
    if '@' in email:
        loc, dom = email.split('@', 1)
        masked = (loc[0] + '***@' + dom) if len(loc) <= 2 else (loc[0] + '***' + loc[-1] + '@' + dom)
    return {
        'ok': True,
        'reference': ref,
        'service': svc,
        'detail': detail,
        'when': when_ist,
        'amount': p['amount'],
        'amountPaise': int(p['amount']) * 100,
        'currency': 'INR',
        'key': os.getenv('RAZORPAY_KEY_ID', '') if not paid and not expired else '',
        'order_id': p.get('order_id') or '',
        'mode': p.get('mode') or mode(),
        'state': 'Expired' if expired else st.get('state'),
        'paid': paid,
        'expired': expired,
        'holdUntil': p.get('hold_until'),
        'emailMasked': masked,
    }


def verify_pay_page(token, data):
    parsed = verify_pay_token(token)
    if not parsed:
        raise ValueError('This payment link is invalid or expired.')
    ref, owner = parsed
    res = request(owner, dict(
        action='verify',
        reference=ref,
        razorpay_order_id=data.get('razorpay_order_id', ''),
        razorpay_payment_id=data.get('razorpay_payment_id', ''),
        razorpay_signature=data.get('razorpay_signature', ''),
    ))
    if res.get('paid'):
        try:
            import notifications
            notifications.poll()
        except Exception:
            pass
    return dict(ok=bool(res.get('paid')), **res)


def _sweep_stale_calls():
    """Recover mid-booking drops when a tab closes without firing /api/end."""
    import desk
    now = booking.stamp()
    cutoff = now - 90
    try:
        with care.connect(readonly=True) as c:
            stale = c.select('desk_calls', ['token'], {'ended': None, 'seen': {'$lt': cutoff}}, limit=20).fetchall()
            if not stale:
                return
            drafts = c.select('booking_calls', ['session'], {'expires': {'$gt': now}}, limit=40).fetchall()
        stale_tokens = {r[0] for r in stale}
        for (sid,) in drafts:
            if desk.token(sid) in stale_tokens:
                desk.recover_dropped_call(sid)
                desk.call(sid, 'end')
                booking.end(sid)
    except Exception:
        pass


_form_slots = threading.BoundedSemaphore(3)

def start_form_job(job):
    # Claim after commit, even when the maintenance worker is busy.
    # The durable queue retains the job on restart or when all slots are in use.
    if not os.getenv('RENDER_EXTERNAL_HOSTNAME') or not _form_slots.acquire(False):
        return
    def run():
        try:
            durable_jobs.run_specific(job)
        except Exception as exc:
            import logging
            logging.warning('Payment link queued for retry (%s)',type(exc).__name__)
        finally:
            _form_slots.release()
    try:
        threading.Thread(target=run,daemon=True,name='form-delivery').start()
    except RuntimeError:
        _form_slots.release()


def watch():
    """Process leased jobs while this service instance is awake."""
    import logging
    ticks = 0
    while True:
        time.sleep(10)
        ticks += 1
        try:
            durable_jobs.run_once()
        except Exception as error:
            logging.warning('Payment worker temporarily unavailable (%s)', type(error).__name__)
        if ticks % 6 == 0:
            _sweep_stale_calls()
