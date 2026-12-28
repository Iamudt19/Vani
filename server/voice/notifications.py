"""Consented provider delivery through the persistent, leased outbox."""
import os
import re
import time
from email.message import EmailMessage

import requests

import booking
import care
import durable_jobs
import services


def whatsapp_ready():
    return all(os.getenv(key) for key in (
        'WHATSAPP_ACCESS_TOKEN', 'WHATSAPP_PHONE_NUMBER_ID',
        'WHATSAPP_PAYMENT_TEMPLATE', 'WHATSAPP_GRAPH_VERSION'))


def whatsapp(number, amount, url):
    if not whatsapp_ready() or not re.fullmatch(r'[6-9][0-9]{9}', number):
        raise ValueError('WhatsApp destination unavailable')
    version = os.environ['WHATSAPP_GRAPH_VERSION']
    sender = os.environ['WHATSAPP_PHONE_NUMBER_ID']
    if not re.fullmatch(r'v[0-9]+\.[0-9]+', version) or not sender.isdigit():
        raise ValueError('WhatsApp configuration invalid')
    response = requests.post(
        f'https://graph.facebook.com/{version}/{sender}/messages',
        headers={'Authorization': 'Bearer '+os.environ['WHATSAPP_ACCESS_TOKEN']},
        json={'messaging_product': 'whatsapp', 'to': '91'+number, 'type': 'template',
              'template': {'name': os.environ['WHATSAPP_PAYMENT_TEMPLATE'],
                           'language': {'code': os.getenv('WHATSAPP_TEMPLATE_LANGUAGE', 'en_US')},
                           'components': [{'type': 'body', 'parameters': [
                               {'type': 'text', 'text': str(amount)},
                               {'type': 'text', 'text': url}]}]}},
        timeout=10, allow_redirects=False)
    if response.status_code != 200 or not response.json().get('messages'):
        raise ValueError('WhatsApp delivery rejected')


def queue_link(c, reference, owner, channel, destination=None, *, key=None):
    """Caller establishes explicit consent; phone channels use booking mobile.
    Supports 'Email', 'SMS', 'WhatsApp', and 'Both' (Email + SMS as separate jobs).
    """
    import checkout
    import payment_email
    p = checkout.get(c, reference, owner)
    active = services.existing(c, reference, include_holds=True)
    if not active or not p['link_url'] or p['state'] != 'Pending':
        raise ValueError('No active payment link')
    if channel == 'Both':
        email_dest = payment_email.address(destination or p.get('notify_email') or '')
        mobile_dest = active['mobile']
        if not email_dest:
            raise ValueError('Invalid email')
        if not re.fullmatch(r'[6-9][0-9]{9}', mobile_dest or ''):
            raise ValueError('Destination differs from verified booking')
        c.update('desk_payments', {'notify_email': email_dest, 'preference': 'Email+SMS'},
                 {'reference': reference, 'token': owner})
        email_key = f'{key}:email' if key else f'{reference}:{p["link_id"]}:Email:{email_dest}'
        sms_key = f'{key}:sms' if key else f'{reference}:{p["link_id"]}:SMS:{mobile_dest}'
        return [
            durable_jobs.enqueue(c, 'notification', email_key,
                dict(reference=reference, owner=owner, event='payment_link', channel='Email',
                     destination=email_dest, link_id=p['link_id'])),
            durable_jobs.enqueue(c, 'notification', sms_key,
                dict(reference=reference, owner=owner, event='payment_link', channel='SMS',
                     destination=mobile_dest, link_id=p['link_id'])),
        ]
    if channel == 'Email':
        destination = payment_email.address(destination or p.get('notify_email') or '')
        if not destination:
            raise ValueError('Invalid email')
        c.update('desk_payments', {'notify_email': destination, 'preference': channel},
                 {'reference': reference, 'token': owner})
    elif channel in ('SMS', 'WhatsApp'):
        destination = destination or active['mobile']
        if destination != active['mobile'] or not re.fullmatch(r'[6-9][0-9]{9}', destination or ''):
            raise ValueError('Destination differs from verified booking')
        c.update('desk_payments', {'preference': channel}, {'reference': reference, 'token': owner})
    else:
        raise ValueError('Unknown delivery channel')
    identity = key or f'{reference}:{p["link_id"]}:{channel}:{destination}'
    return durable_jobs.enqueue(c, 'notification', identity,
        dict(reference=reference, owner=owner, event='payment_link', channel=channel,
             destination=destination, link_id=p['link_id']))


def enqueue_due(c):
    """Repeated scheduling uses stable IDs, including inside payment transactions."""
    ids = []
    for ref, owner, state, payment_id, to, receipt, opt_in, feedback, booking_state in c.select(
            'desk_payments', ['reference', 'token', 'state', 'payment_id',
                             'notify_email', 'receipt', 'survey_opt_in', 'feedback',
                             'booking_state']):
        if not to:
            continue
        events = []
        active = services.existing(c, ref) if state == 'Pending' and booking_state == 'pay_at_counter' else None
        if active:
            events.append(('booking_confirmation', active['original']))
        if state in ('Test paid', 'Paid') and payment_id and receipt != 'sent':
            events.append(('receipt', payment_id))
        if opt_in == 'yes' and feedback != 'sent' and c.select('desk_calls', ['1'],
                {'token': owner, 'ended': {'$ne': None}}).fetchone():
            events.append(('feedback', 'ended'))
        for event, identity in events:
            payload = dict(reference=ref, owner=owner, event=event, channel='Email')
            if event == 'booking_confirmation':
                payload['scheduled_start'] = active['original']
            ids.append(durable_jobs.enqueue(c, 'notification', f'{ref}:{event}:{identity}',
                       payload))
    return ids


def queue_waitlist_alerts(c):
    """Notify offered waitlist entries with a 15-minute claim window."""
    ids = []
    if not c.has_table('waitlist_alerts'):
        return ids
    now = int(time.time())
    for alert_id, entry_id, slot_id, expires in c.select(
        'waitlist_alerts', ['id', 'entry', 'slot', 'expires'],
        {'status': 'Offered', 'expires': {'$gt': now}},
    ).fetchall():
        entry = c.select('waitlist', ['service', 'resource', 'patient', 'mobile'], {'id': entry_id}).fetchone()
        slot = c.select('waitlist_slots', ['start'], {'id': slot_id}).fetchone()
        if not entry or not slot:
            continue
        ids.append(durable_jobs.enqueue(c, 'notification', f'waitlist:{alert_id}', dict(
            reference=entry_id, owner='waitlist', event='waitlist_offer', channel='SMS',
            mobile=entry[3], service=entry[0], resource=entry[1], patient=entry[2],
            start=slot[0], expires=expires,
        )))
    return ids


def queue_doctor_delay(c, doctor_id, minutes=30):
    """Queue delay alerts for upcoming confirmed appointments today for doctor_id."""
    doc = c.select('doctors', ['name'], {'id': doctor_id}).fetchone()
    if not doc:
        raise ValueError('Doctor not found')
    doc_name = 'Dr. ' + doc[0]
    today_str = str(care.now().date())
    now = int(time.time())
    queued = 0
    for ref, patient, clock in c.select(
        'appointments', ['id', 'patient', 'time'],
        {'doctor': doctor_id, 'date': today_str, 'status': 'Confirmed'},
    ).fetchall():
        start_ts = services.epoch(today_str, clock)
        if start_ts < now - 900:
            continue
        pay = c.select('desk_payments', ['token', 'notify_email'], {'reference': ref}).fetchone()
        if not pay or not pay[1]:
            continue
        durable_jobs.enqueue(c, 'notification', f'delay:{ref}:{minutes}:{now//300}', dict(
            reference=ref, owner=pay[0], event='doctor_delay', channel='Email',
            doctor=doc_name, patient=patient, minutes=int(minutes), scheduled_start=start_ts,
        ))
        queued += 1
    return {'doctor': doc_name, 'minutes': int(minutes), 'queued': queued}


def queue_post_call_summary(c, owner):
    """Queue a deterministic post-call care recap for the latest booking with email."""
    row = c.select('desk_payments', ['reference', 'notify_email'],
                   {'token': owner}, order=[('_order', -1)], limit=1).fetchone()
    if not row or not row[1]:
        return None
    ref = row[0]
    return durable_jobs.enqueue(c, 'notification', f'summary:{owner}:{ref}', dict(
        reference=ref, owner=owner, event='post_call_summary', channel='Email',
    ))


def send_job(job):
    import checkout
    import delivery
    import labs
    import payment_email
    data = job['payload']
    ref, owner, event = (data[k] for k in ('reference', 'owner', 'event'))
    if event == 'waitlist_offer':
        when_s = booking.display(int(data['start'])) + ' IST'
        mins = max(1, (int(data['expires']) - int(time.time())) // 60)
        msg = (f"CarePlus: A {data['service']} slot ({data['resource']}) opened for {when_s}. "
               f"Call Vani within {mins} min to claim it. Ref {ref}.")
        delivery.send(data['mobile'], msg)
        return
    with care.connect(readonly=True) as c:
        p = checkout.get(c, ref, owner)
        active = services.existing(c, ref, include_holds=event=='payment_link')
        if event in ('receipt', 'feedback') and p.get(event) == 'sent':
            return
        if event == 'payment_link':
            if data['channel']=='Email' and data['destination']!=p.get('notify_email'):
                return
            if (not active or p['state'] != 'Pending' or p['link_id'] != data['link_id']
                    or (p.get('hold_until') and int(p['hold_until']) <= int(time.time()))):
                return
            channel = data['channel']
            destination = data['destination']
            if channel in ('SMS', 'WhatsApp') and destination != active['mobile']:
                raise ValueError('Booking recipient changed')
            if channel == 'WhatsApp':
                whatsapp(destination, p['amount'], p['link_url'])
                return
            if channel == 'SMS':
                label = 'TEST ' if p.get('mode', 'test') != 'live' else ''
                delivery.send(destination, f"Vani {label}deposit INR {p['amount']}. {p['link_url']}")
                return
            subject = f'Vani payment link | {ref}'
            body = (f"Booking: {ref}\nDeposit INR {p['amount']}: {p['link_url']}\n"
                    'This link expires. Your booking is awaiting verified online payment.\n')
            if p.get('mode', 'test') != 'live':
                body += 'TEST MODE: no real money is collected.\n'
            if owner.startswith('form-REQ-'):
                body += f"Form reference: {owner[5:]}\nScheduled: {booking.display(active['original'])} IST\nPay before: {booking.display(p['hold_until'])} IST\n"
            to = destination
        elif event == 'booking_confirmation':
            if (not active or p['state'] != 'Pending' or p.get('booking_state') != 'pay_at_counter'
                    or active['original'] != data['scheduled_start']):
                return  # cancelled, paid or rescheduled since the job was queued
            detail = active['resource']
            if active['service'] == 'Doctor':
                doctor = c.select('doctors', ['name'], {'id': detail}).fetchone()
                if doctor:
                    detail = 'Dr. '+doctor[0]
            subject = f'Vani booking confirmation | {ref}'
            prep = labs.prep_note(active['resource']) if active['service'] == 'Lab' else ''
            import booking_forms, checkin
            req_id = booking_forms.linked_req_id(c, ref)
            id_line = f'Unique Booking ID: {ref}' + (f' (Form Ref: {req_id})' if req_id else '')
            qr_info = checkin.pass_info(ref, int(active['original']) + 14 * 86400)
            body = (f"Your reservation is saved.\n{id_line}\n"
                    f"Service: {active['service']} — {detail}\n"
                    f"Scheduled: {booking.display(active['original'])} IST\n"
                    'Booking status: pay at counter\nPayment: unpaid. Please pay at reception.\n'
                    f"Reception Check-In QR Pass: {qr_info['checkinUrl']}\n"
                    'Call Vani anytime with this ID to check your booking.\n'
                    'This message does not confirm an online payment.\n')
            if prep:
                body += f"\nPre-visit preparation:\n- {prep}\n"
            to = p.get('notify_email')
        elif event == 'receipt':
            if p['state'] not in ('Test paid', 'Paid') or not p['payment_id'] or not active:
                return
            detail = active['resource']
            if active['service'] == 'Doctor':
                doctor = c.select('doctors', ['name'], {'id': detail}).fetchone()
                if doctor:
                    detail = 'Dr. '+doctor[0]
            subject = f'Vani payment received | {ref}'
            prep = labs.prep_note(active['resource']) if active['service'] == 'Lab' else ''
            import booking_forms, checkin
            req_id = booking_forms.linked_req_id(c, ref)
            id_line = f'Unique Booking ID: {ref}' + (f' (Form Ref: {req_id})' if req_id else '')
            qr_info = checkin.pass_info(ref, int(active['original']) + 14 * 86400)
            body = (f"Your INR {p['amount']} deposit was verified.\n{id_line}\n"
                    f"Service: {active['service']} — {detail}\nStatus: confirmed\n"
                    f"Scheduled: {booking.display(active['original'])} IST\n"
                    f"Payment ID: {p['payment_id']}\n"
                    f"Instant Reception Check-In QR Pass: {qr_info['checkinUrl']}\n"
                    f"Quote ID {ref} anytime on a Vani call to confirm status.\n")
            if prep:
                body += f"\nPre-visit preparation:\n- {prep}\n"
            if p['state'] == 'Test paid':
                body += 'TEST MODE: no real money was charged.\n'
            to = p.get('notify_email')
        elif event == 'doctor_delay':
            subject = f"Schedule update: {data['doctor']} delayed ~{data['minutes']} min"
            body = (f"Hello {data.get('patient') or 'Patient'},\n\n"
                    f"{data['doctor']} is running approximately {data['minutes']} minutes behind schedule.\n"
                    f"Booking: {ref}\nOriginal slot: {booking.display(int(data['scheduled_start']))} IST\n"
                    'Please plan your arrival accordingly. Contact CarePlus Hospital reception if you need to reschedule.\n')
            to = p.get('notify_email')
        elif event == 'post_call_summary':
            if not active:
                return
            detail = active['resource']
            if active['service'] == 'Doctor':
                doctor = c.select('doctors', ['name'], {'id': detail}).fetchone()
                if doctor:
                    detail = 'Dr. '+doctor[0]
            prep = labs.prep_note(active['resource']) if active['service'] == 'Lab' else ''
            subject = f'Your CarePlus call summary | {ref}'
            body = (f"Thank you for calling CarePlus Hospital, Patna.\n\n"
                    f"Booking: {ref}\nService: {active['service']} — {detail}\n"
                    f"Scheduled: {booking.display(active['original'])} IST\n"
                    f"Deposit status: ₹{p['amount']} ({p['state']})\n"
                    'OPD hours: Mon–Sat, 8 AM–8 PM IST\n'
                    'Emergency: Available 24 hours (for emergencies, call local emergency services immediately).\n')
            if prep:
                body += f"\nPre-visit preparation:\n- {prep}\n"
            to = p.get('notify_email')
        elif event == 'feedback':
            if p.get('survey_opt_in') != 'yes' or not c.select('desk_calls', ['1'],
                    {'token': owner, 'ended': {'$ne': None}}).fetchone():
                return
            subject = 'How was your Vani call?'
            body = ('Please reply with a rating from 1 to 5 and one thing we could improve. '
                    'Please leave out personal and medical details.')
            to = p.get('notify_email')
        else:
            raise ValueError('Unknown notification')
    if not to or not payment_email.configured():
        raise ValueError('Email unavailable')
    msg = EmailMessage()
    msg['To'] = to
    msg['Subject'] = subject
    msg['Message-ID'] = f'<vani-{job["id"]}@notifications.vani.invalid>'
    msg.set_content(body)
    try:
        payment_email.transmit(msg)
    except Exception:
        if event in ('receipt', 'feedback'):
            care.transact(lambda c: c.update('desk_payments', {event: 'failed'},
                          {'reference': ref, 'token': owner}), guards=[])
        raise
    if event=='payment_link' and owner.startswith('form-REQ-') and data['channel']=='Email':
        try:
            care.transact(lambda c:c.update('booking_forms',{'state':'Link emailed'},
                          {'id':owner[5:],'reference':ref}),guards=[])
        except Exception:
            import logging
            logging.warning('Payment email accepted but form status update failed')
    if event in ('receipt', 'feedback'):
        care.transact(lambda c: c.update('desk_payments', {event: 'sent'},
                      {'reference': ref, 'token': owner}), guards=[])


def dispatch(ref, owner, event):
    if event not in ('receipt', 'feedback', 'booking_confirmation'):
        raise ValueError('Unknown notification')
    poll()


def poll():
    ids = care.transact(enqueue_due, guards=[])
    for identity in ids:
        try:
            durable_jobs.run_specific(identity)
        except Exception:
            pass  # failure is durably retryable without changing payment truth
