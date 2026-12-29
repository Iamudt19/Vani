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
        email_key = f'{key}:email' if key else f'{reference}:{p["link_id"] or p["order_id"]}:Email:{email_dest}'
        sms_key = f'{key}:sms' if key else f'{reference}:{p["link_id"] or p["order_id"]}:SMS:{mobile_dest}'
        return [
            durable_jobs.enqueue(c, 'notification', email_key,
                dict(reference=reference, owner=owner, event='payment_link', channel='Email',
                     destination=email_dest, link_id=p['link_id'] or p['order_id'])),
            durable_jobs.enqueue(c, 'notification', sms_key,
                dict(reference=reference, owner=owner, event='payment_link', channel='SMS',
                     destination=mobile_dest, link_id=p['link_id'] or p['order_id'])),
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
    effective_link_id = p['link_id'] or p['order_id']
    identity = key or f'{reference}:{effective_link_id}:{channel}:{destination}'
    return durable_jobs.enqueue(c, 'notification', identity,
        dict(reference=reference, owner=owner, event='payment_link', channel=channel,
             destination=destination, link_id=effective_link_id))


def enqueue_due(c):
    """Repeated scheduling uses stable IDs, including inside payment transactions."""
    ids = []
    for ref, owner, state, payment_id, to, receipt, opt_in, feedback, booking_state, link_id, link_url, hold_until in c.select(
            'desk_payments', ['reference', 'token', 'state', 'payment_id',
                             'notify_email', 'receipt', 'survey_opt_in', 'feedback',
                             'booking_state', 'link_id', 'link_url', 'hold_until']):
        if not to:
            continue
        if (state == 'Pending' and owner and str(owner).startswith('form-REQ-')
                and link_id and link_url and hold_until and int(hold_until) > int(time.time())
                and c.has_table('booking_forms')):
            frow = c.select('booking_forms', ['state'], {'id': str(owner)[5:], 'reference': ref}).fetchone()
            if frow and frow[0] != 'Link emailed':
                ids.append(durable_jobs.enqueue(
                    c, 'notification', f'{ref}:{link_id}:Email:{to}',
                    dict(reference=ref, owner=owner, event='payment_link', channel='Email',
                         destination=to, link_id=link_id)))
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
            if (not active or p['state'] != 'Pending' or (p['link_id'] or p['order_id']) != data['link_id']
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
            specialty = ''
            patient_name = ''
            if active['service'] == 'Doctor':
                doctor = c.select('doctors', ['name', 'specialty'], {'id': detail}).fetchone()
                if doctor:
                    detail = 'Dr. ' + doctor[0]
                    specialty = doctor[1] or ''
                appt_row = c.select('appointments', ['patient'], {'id': ref}).fetchone()
                if appt_row and appt_row[0]:
                    patient_name = str(appt_row[0])
            elif active['service'] == 'Bed':
                b_row = c.select('bookings', ['patient'], {'id': ref}).fetchone()
                if b_row and b_row[0]:
                    patient_name = str(b_row[0])
            elif active['service'] == 'Lab':
                l_row = c.select('labs', ['patient'], {'id': ref}).fetchone()
                if l_row and l_row[0]:
                    patient_name = str(l_row[0])
            elif active['service'] == 'Ambulance':
                t_row = c.select('trips', ['patient'], {'id': ref}).fetchone()
                if t_row and t_row[0]:
                    patient_name = str(t_row[0])
            detail_full = f'{detail} ({specialty})' if specialty else detail
            when_ist = f"{booking.display(active['original'])} IST"
            subject = f'CarePlus Confirmed | बुकिंग पक्की | {ref}'
            prep = labs.prep_note(active['resource']) if active['service'] == 'Lab' else ''
            import booking_forms, checkin
            from html import escape as _esc
            req_id = booking_forms.linked_req_id(c, ref)
            id_line = f'Unique Booking ID: {ref}' + (f' (Form Ref: {req_id})' if req_id else '')
            qr_info = checkin.pass_info(ref, int(active['original']) + 14 * 86400)
            qr_url = qr_info['checkinUrl']
            qr_hosted = (os.getenv('RENDER_EXTERNAL_URL', 'https://vani-rfih.onrender.com').rstrip('/')
                         + qr_info['checkinQrUrl'])
            test_mode = p['state'] == 'Test paid'
            patient_line = f'Patient: {patient_name}\n' if patient_name else ''
            body = (
                f"=== ENGLISH ===\n"
                f"Booking Confirmed — CarePlus Hospital, Patna, Bihar\n"
                f"Your INR {p['amount']} deposit was verified.\n"
                f"{id_line}\n"
                f"{patient_line}"
                f"Service: {active['service']} — {detail_full}\n"
                f"Status: confirmed\n"
                f"Scheduled: {when_ist}\n"
                f"Payment ID: {p['payment_id']}\n"
                f"Hospital Address: CarePlus Hospital, Patna, Bihar (OPD: Mon-Sat, 8 AM-9 PM IST | Emergency: 24 hours)\n"
                f"Reception Check-In QR Pass: {qr_url}\n"
                f"Show the QR code attached in this email at hospital reception for instant check-in.\n"
                + (f"Pre-visit preparation: {prep}\n" if prep else '')
                + (f"TEST MODE: no real money was charged.\n" if test_mode else '')
                + f"\n=== हिन्दी (HINDI) ===\n"
                f"आपकी बुकिंग पक्की हो गई है — केयरप्लस हॉस्पिटल, पटना, बिहार\n"
                f"आपका ₹{p['amount']} का भुगतान सत्यापित हो गया है।\n"
                f"बुकिंग आईडी: {ref}" + (f" (फॉर्म आईडी: {req_id})" if req_id else '') + "\n"
                + (f"मरीज़ का नाम: {patient_name}\n" if patient_name else '')
                + f"सेवा / डॉक्टर: {active['service']} — {detail_full}\n"
                f"समय: {when_ist}\n"
                f"भुगतान आईडी: {p['payment_id']}\n"
                f"अस्पताल पहुँचकर रिसेप्शन पर इस ईमेल का QR कोड दिखाएँ और तुरंत चेक-इन करें।\n"
                f"QR पास लिंक: {qr_url}\n"
                + (f"टेस्ट मोड: कोई वास्तविक पैसे नहीं काटे गए हैं।\n" if test_mode else '')
                + f"\n=== HINGLISH ===\n"
                f"Aapki booking confirm ho gayi hai! {detail_full} ke liye aapka slot {when_ist} par fix hai. "
                f"Booking ID: {ref}. Hospital reception par is email mein diya QR code scan karwa kar turant check-in karein.\n"
            )
            qr_png_bytes = checkin.qr_png(qr_url)
            qr_img_src = 'cid:checkin_qr' if qr_png_bytes else _esc(qr_hosted)
            test_banner = (
                '<div style="background:#fef3c7;color:#92400e;padding:8px 12px;border-radius:8px;font-size:12px;margin-bottom:14px;">'
                '<strong>TEST MODE</strong> · No real money was charged. / कोई वास्तविक पैसे नहीं काटे गए।</div>'
                if test_mode else ''
            )
            prep_row = (
                f'<tr><td style="padding:6px 0;color:#64748b;">Preparation</td><td style="padding:6px 0;font-weight:600;">{_esc(prep)}</td></tr>'
                if prep else ''
            )
            patient_row = (
                f'<tr><td style="padding:6px 0;color:#64748b;">Patient / मरीज़</td><td style="padding:6px 0;font-weight:600;">{_esc(patient_name)}</td></tr>'
                if patient_name else ''
            )
            req_row = (
                f'<tr><td style="padding:6px 0;color:#64748b;">Form Ref</td><td style="padding:6px 0;font-weight:600;">{_esc(req_id)}</td></tr>'
                if req_id else ''
            )
            html_body = f"""<!doctype html>
<html><body style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;background:#f8fafc;margin:0;padding:20px;color:#0f172a;">
  <div style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:16px;padding:24px;">
    <div style="border-bottom:1px solid #e2e8f0;padding-bottom:14px;margin-bottom:16px;">
      <div style="font-size:12px;font-weight:700;color:#0f766e;letter-spacing:.04em;text-transform:uppercase;">CarePlus Hospital · Patna, Bihar</div>
      <h1 style="margin:6px 0 2px;font-size:22px;color:#0f172a;">Booking Confirmed · बुकिंग पक्की</h1>
      <div style="font-size:13px;color:#475569;">Aapki booking confirm ho gayi hai</div>
    </div>
    {test_banner}
    <div style="text-align:center;background:#f0fdf4;border:1px solid #86efac;border-radius:12px;padding:16px;margin-bottom:18px;">
      <div style="font-size:12px;font-weight:700;color:#15803d;margin-bottom:8px;">SCAN AT HOSPITAL RECEPTION · रिसेप्शन पर स्कैन करें</div>
      <img src="{qr_img_src}" alt="Check-In QR Code for {_esc(ref)}" width="180" height="180" style="background:#ffffff;padding:8px;border-radius:10px;border:1px solid #bbf7d0;display:block;margin:0 auto;" />
      <div style="font-size:13px;font-weight:700;color:#14532d;margin-top:8px;">ID: {_esc(ref)}</div>
      <div style="margin-top:8px;"><a href="{_esc(qr_url)}" style="color:#0f766e;font-size:12px;text-decoration:underline;">Open Check-In Pass Link</a></div>
    </div>
    <table style="width:100%;border-collapse:collapse;font-size:14px;margin-bottom:16px;">
      <tr><td style="padding:6px 0;color:#64748b;">Booking ID / आईडी</td><td style="padding:6px 0;font-weight:700;">{_esc(ref)}</td></tr>
      {req_row}
      {patient_row}
      <tr><td style="padding:6px 0;color:#64748b;">Service / डॉक्टर</td><td style="padding:6px 0;font-weight:600;">{_esc(active['service'])} — {_esc(detail_full)}</td></tr>
      <tr><td style="padding:6px 0;color:#64748b;">Date &amp; Time / समय</td><td style="padding:6px 0;font-weight:600;">{_esc(when_ist)}</td></tr>
      <tr><td style="padding:6px 0;color:#64748b;">Amount Paid / भुगतान</td><td style="padding:6px 0;font-weight:600;">₹{_esc(str(p['amount']))} (Verified)</td></tr>
      <tr><td style="padding:6px 0;color:#64748b;">Payment ID</td><td style="padding:6px 0;font-family:monospace;font-size:12px;">{_esc(str(p['payment_id']))}</td></tr>
      {prep_row}
      <tr><td style="padding:6px 0;color:#64748b;">Status / स्थिति</td><td style="padding:6px 0;font-weight:700;color:#15803d;">Confirmed · पक्का</td></tr>
    </table>
    <div style="border-top:1px solid #e2e8f0;padding-top:14px;font-size:12.5px;color:#475569;line-height:1.55;">
      <p style="margin:0 0 8px;"><strong>English:</strong> Please arrive 10 minutes early and show the QR code above at CarePlus Hospital reception (Patna, Bihar). OPD: Mon–Sat, 8 AM–9 PM IST · Emergency: 24 hours.</p>
      <p style="margin:0 0 8px;"><strong>हिन्दी:</strong> कृपया समय से 10 मिनट पहले पहुँचें और रिसेप्शन पर ऊपर दिया गया QR कोड दिखाकर तुरंत चेक-इन करें। इमरजेंसी सेवा 24 घंटे उपलब्ध है।</p>
      <p style="margin:0;"><strong>Hinglish:</strong> Kripya 10 minute pehle pahunchein aur reception par upar wala QR code dikhakar turant check-in karein. Zaroorat hone par ID <strong>{_esc(ref)}</strong> batakar Vani se status check kar sakte hain.</p>
    </div>
  </div>
</body></html>"""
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
    if locals().get('html_body'):
        msg.add_alternative(html_body, subtype='html')
        if locals().get('qr_png_bytes'):
            html_part = msg.get_body(preferencelist=('html',))
            if html_part is not None:
                html_part.add_related(
                    qr_png_bytes,
                    maintype='image',
                    subtype='png',
                    cid='checkin_qr',
                    filename=f'{ref}-checkin-qr.png',
                    disposition='inline',
                )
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
