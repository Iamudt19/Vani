"""Razorpay test deposits. One checkout channel per booking, amounts from storage."""
import os
import re
import threading
import time
import uuid

import razorpay
import booking
import care
import delivery
import services
from server.tools.razorpay_checkout import (create_razorpay_order,verify_razorpay_signature,
                                            RazorpayAuthError,RazorpayAPIError)

# Vani runs as one threaded process. Serialize provider requests per booking.
locks=[threading.RLock() for _ in range(64)]


def setup(c):
    if c.is_mongo:return
    fields={row[1] for row in c.execute('PRAGMA table_info(desk_payments)')}
    for key in ('link_id','link_url','payment_id','paid_at','sms_id','link_ref','sent_at','preference','notify_email','receipt','survey_opt_in','feedback'):
        if key not in fields:
            c.execute(f'ALTER TABLE desk_payments ADD COLUMN {key} TEXT')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS payment_id_unique ON desk_payments(payment_id)')


def enabled():
    return os.getenv('RAZORPAY_KEY_ID','').startswith('rzp_test_') and bool(os.getenv('RAZORPAY_KEY_SECRET'))


def client():
    if not enabled():raise RazorpayAuthError()
    return razorpay.Client(auth=(os.environ['RAZORPAY_KEY_ID'],os.environ['RAZORPAY_KEY_SECRET']))


def prepare(c,owner,ref,active,r):
    if not active:
        c.update('desk_payments', {'state': 'Cancelled'}, {'$and': [{'$and': [{'reference': {'$eq': ref}}, {'state': {'$eq': 'Pending'}}]}, {'link_id': {'$eq': None}}]})
        return
    table,amount={'Doctor':('appointment_contacts','fee'),'Lab':('labs','fee'),
                  'Ambulance':('trips','fee'),'Bed':('bookings','total')}[active['service']]
    fee=c.select(table,[amount],{'id':ref}).fetchone()
    if not fee or fee[0]<1 or active.get('status')=='Pending approval':return
    c.upsert('desk_payments',{'reference':ref},{'token':owner},dict(amount=min(fee[0],500),state='Pending'))
    p=get(c,ref,owner)
    if p['state']=='Pending':
        r.update(razorpay=enabled(),deposit=p['amount'])


def get(c,ref,owner):
    row=c.select('desk_payments', None, where={'$and': [{'reference': {'$eq': ref}}, {'token': {'$eq': owner}}]})
    item=row.fetchone()
    if not item:raise ValueError()
    return dict(zip([k[0] for k in row.description],item))


def status(p):
    state=p['state']
    paid=state=='Test paid' and bool(p['payment_id'] and p['paid_at'])
    message=(f"Your test deposit of {p['amount']} rupees has been verified." if paid else
             'Payment is pending.' if state=='Pending' else
             'Demo only. No payment was collected.' if state=='Simulated' else
             'Payment has not been verified. Please check with reception.')
    return dict(reference=p['reference'],state=state,paid=paid,message=message,
                amount=p['amount'],preference=p.get('preference'))


def reconcile(p,payment_id=None):
    ref=p['reference']
    if p['state']!='Pending' or not (p['link_id'] or p['order_id']):return status(p)
    api=client()
    amount=p['amount']*100
    if p['link_id']:
        link=api.payment_link.fetch(p['link_id'],timeout=8)
        if link['id']!=p['link_id'] or link['amount']!=amount or link['currency']!='INR' or link['reference_id']!=p['link_ref']:
            raise ValueError()
        with care.connect() as c:
            active=services.existing(c,ref)
        if not active and link['status']=='created':
            link=api.payment_link.cancel(p['link_id'],timeout=8)
        if link['status'] in ('expired','cancelled'):
            p['state']=link['status'].title()
            with care.connect() as c:
                c.update('desk_payments', {'state': p['state']}, {'$and': [{'reference': {'$eq': ref}}, {'state': {'$eq': 'Pending'}}]})
            return status(p)
        if link['status']!='paid' or link['amount_paid']!=amount:return status(p)
        payment_id=next((x.get('payment_id') or x.get('id') for x in link.get('payments') or [] if x.get('amount',amount)==amount and x.get('status','captured')=='captured'),None)
        if not payment_id:return status(p)
    elif not payment_id:
        items=api.order.payments(p['order_id'],timeout=8)['items']
        payment_id=next((x['id'] for x in items if x['status']=='captured'),None)
        if not payment_id:return status(p)
    payment=api.payment.fetch(payment_id,timeout=8)
    if (payment['id']!=payment_id or payment['amount']!=amount or payment['currency']!='INR'
        or (p['order_id'] and payment['order_id']!=p['order_id'])):raise ValueError()
    if payment['status']!='captured' or not payment['captured']:return status(p)
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        state='Test paid' if services.existing(c,ref) else 'Review cancelled booking'
        c.update('desk_payments', {'state': state, 'payment_id': payment_id, 'paid_at': int(time.time()), 'order_id': payment['order_id']}, {'$and': [{'reference': {'$eq': ref}}, {'state': {'$eq': 'Pending'}}]})
        return status(get(c,ref,p['token']))


def request(owner,data):
    action,ref=data['action'],data['reference']
    if not isinstance(ref,str) or not owner:raise ValueError()
    with locks[hash(ref)%len(locks)]:
        with care.connect() as c:
            p=get(c,ref,owner)
            active=services.existing(c,ref)
        if action=='status':return reconcile(p)
        amount=p['amount']*100
        if amount<100 or type(data.get('amount',amount))!=int or data.get('amount',amount)!=amount or data.get('currency','INR')!='INR':
            raise ValueError()
        if action=='verify':
            order,pid,sig=(data[k] for k in ('razorpay_order_id','razorpay_payment_id','razorpay_signature'))
            if (not all(isinstance(x,str) and x.isascii() for x in (order,pid,sig)) or not order or order!=p['order_id']
                or p['link_id'] or not re.fullmatch(r'pay_[a-zA-Z0-9]+',pid)
                or not verify_razorpay_signature(razorpay_order_id=p['order_id'],razorpay_payment_id=pid,razorpay_signature=sig)
                or (p['payment_id'] and p['payment_id']!=pid)):raise ValueError()
            return reconcile(p,pid)
        if not active or p['state']!='Pending':raise ValueError()
        if active['service']!='Bed' and active['original']<=booking.stamp():raise ValueError()
        if action=='sandbox' and not (p['order_id'] or p['link_id']):
            with care.connect() as c:
                c.update('desk_payments', {'state': 'Simulated'}, {'$and': [{'reference': {'$eq': ref}}, {'state': {'$eq': 'Pending'}}]})
            return dict(message='Simulated · No real payment taken.',state='Simulated')
        if not enabled():raise RazorpayAuthError()
        if action=='order' and not p['link_id']:
            if not p['order_id']:
                result=create_razorpay_order(amount_paise=amount,receipt=ref+'-'+uuid.uuid4().hex[:12])
                if result['amount']!=amount or result['currency']!='INR':raise RazorpayAPIError()
                p['order_id']=result['order_id']
                with care.connect() as c:
                    c.update('desk_payments', {'order_id': p['order_id']}, {'reference': {'$eq': ref}})
            return dict(key=os.environ['RAZORPAY_KEY_ID'],order_id=p['order_id'],amount=amount,currency='INR')
        raise ValueError()


def deliver_link(owner,ref,deliver,sid=None,*,contact=None,provider_email=None):
    with locks[hash(ref)%len(locks)]:
        with care.connect() as c:
            p=get(c,ref,owner)
            active=services.existing(c,ref)
            if (not active or (sid and not delivery.verified(c,sid,active['mobile'])) or p['order_id']
                or p['state']!='Pending' or time.time()-int(p['sent_at'] or 0)<60):raise ValueError()
        if p['link_id'] and reconcile(p)['state']!='Pending':raise ValueError()
        if not p['link_id']:
            key=uuid.uuid4().hex
            request_data=dict(amount=p['amount']*100,currency='INR',reference_id=key,
                 description='Vani test deposit',expire_by=int(time.time())+3600,
                 notify=dict(sms=False,email=False),accept_partial=False)
            if provider_email:
                request_data["customer"] = {"email": provider_email}
            link=client().payment_link.create(request_data,timeout=8)
            if not re.fullmatch(r'https://(?:[a-zA-Z0-9-]+\.)*(?:rzp\.io|rzp\.co|razorpay\.com)/[^\s]+',link['short_url']):
                raise RazorpayAPIError()
            p.update(link_url=link['short_url'],link_id=link['id'])
            with care.connect() as c:
                c.update('desk_payments', {'link_id': p['link_id'], 'link_url': p['link_url'], 'link_ref': key}, {'reference': {'$eq': ref}})
        with care.connect() as c:
            c.update('desk_payments', {'sent_at': int(time.time())}, {'reference': {'$eq': ref}})
        if contact:
            with care.connect() as c:
                c.update('desk_payments', contact, {'reference':ref, 'token':owner})
            if provider_email:
                api = client().payment_link
                details = api.fetch(p['link_id'],timeout=8)
                if (details.get('customer') or {}).get('email','').lower() != provider_email.lower():
                    raise ValueError('The existing payment link belongs to another recipient.')
                api.notifyBy(p['link_id'],'email',timeout=8)
            else:
                deliver(p['amount'],p['link_url'])
        elif sid:
            msg=delivery.send(active['mobile'],f"Vani TEST deposit INR {p['amount']}. No real charge. {p['link_url']}")
            with care.connect() as c:
                c.update('desk_payments', {'sms_id': msg}, {'reference': {'$eq': ref}})
        else:
            deliver(p['amount'],p['link_url'])


def link_sms(owner,sid,ref):
    if not sid:raise ValueError()
    deliver_link(owner,ref,None,sid)


def watch():
    while True:
        time.sleep(30)
        with care.connect() as c:
            rows=c.select('desk_payments', ['reference', 'token'], where={'$and': [{'state': {'$eq': 'Pending'}}, {'$or': [{'link_id': {"$ne": None}}, {'order_id': {"$ne": None}}]}]}).fetchall()
        import notifications
        try:
            notifications.poll()
        except Exception:
            import logging
            logging.warning('Notification polling unavailable')
        for ref,owner in rows:
            try:request(owner,dict(reference=ref,action='status'))
            except Exception:continue  # temporary failure, never assume success
