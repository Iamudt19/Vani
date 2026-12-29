"""Public checkout after mobile verification. Never call providers in a transaction."""
import json
import os
import re
import time

import booking
import care
import checkout
import delivery
import desk
import durable_jobs
import notifications
import payment_email
import services


def handle(sid, question, lang, mailbox):
    owner = desk.token(sid)
    value = question.lower().strip(' .!?।')
    counter = bool(re.search(r'\b(counter|reception|cash|pay later)\b|रिसेप्शन', value)) and not re.search(r'\b(online|email|e-?mail|link)\b', value)
    yes = payment_email.is_affirmative(value)
    online_choice = bool(re.search(r'\b(online|email|e-?mail|gmail|mail|link|deposit|razorpay|pay|both|sms|text|message|phone)\b|ऑनलाइन|ईमेल|लिंक', value)) and not counter
    def save(c):
        row = c.select('booking_calls', ['state','expires'], {'session':sid}).fetchone()
        if not row or row[1] <= booking.stamp():
            booking.cancel(c,sid)
            return booking.result('This request expired. Please start again.')
        draft = json.loads(row[0])
        stage = draft['step']
        if stage not in ('confirm','email','email-confirm','checkout'):
            return booking.result('Your request changed. Please review it again.')
        if value in ('cancel','stop','cancel booking','रद्द'):
            booking.cancel(c,sid)
            return booking.result('Request cancelled. No payment was taken.')
        if not delivery.verified(c,sid,draft['mobile']):
            booking.cancel(c,sid)
            return booking.result('Mobile verification expired. Please restart your booking.')

        def ask(step,text,**fields):
            draft.update(step=step,prompt=text)
            c.update('booking_calls',{'state':json.dumps(draft)},{'session':sid})
            return booking.result(text,step=step,service='Payment',**fields)

        if stage=='confirm':
            # Allow single-field edits (name, age, email, mobile, time) directly on confirm!
            edit = services._apply_confirm_edit(c, draft, question, value, booking.stamp()) if 'service' in draft else None
            if edit:
                action_kind, msg = edit
                if action_kind == 'verify':
                    code = delivery.issue(c, sid, draft)
                    draft.update(step='mobile' if not code else 'otp', prompt=msg)
                    c.update('booking_calls', {'state': json.dumps(draft)}, {'session': sid})
                    return booking.result(msg + ('Wait before retrying.' if not code else 'Please enter the six-digit verification code.'),
                                          step=draft['step'], service=draft.get('service', 'Doctor'))
                if action_kind == 'review':
                    head = services._details_summary(draft) or draft.get('name', '')
                    text = (f"{msg}{head}. {draft.get('label', '')}, {services.when(draft['start'])}. "
                            f"Estimated charge {draft.get('fee', '')} rupees. Say confirm to proceed, tell me any detail to change, or say stop.")
                    return ask('confirm', text, emailPreview=draft.get('email'))
                return ask('confirm', msg)
        if stage=='confirm' and not (yes or counter or online_choice):
            return ask('confirm',draft.get('prompt','Confirm the details to continue or say cancel.'))
        if stage=='confirm' or value in ('change email','edit email','no'):
            if stage == 'confirm' and draft.get('email') and value not in ('change email', 'edit email', 'no'):
                draft['counter'] = counter
                return ask(
                    'email-confirm',
                    payment_email.confirm_prompt(draft['email'], lang) + ' Say yes to send the payment link there, or give a different email.',
                    emailPreview=draft['email'],
                )
            draft.pop('email',None)
            draft['counter']=counter
            return ask('email','What email address should receive your payment link or counter confirmation? You can say it like name at gmail dot com, or type it.' if lang=='en' else 'पेमेंट लिंक या बुकिंग की पुष्टि के लिए ईमेल बोलें या टाइप करें।')
        email_yes = payment_email.confirmed(value)
        if stage=='email' or (stage=='email-confirm' and not email_yes and not counter):
            edited = payment_email.apply_email_edit(draft.get('email'), question) if stage == 'email-confirm' else None
            address = edited or payment_email.address(question)
            if not address:
                return ask('email','I didn’t catch a complete email address. Please say it like name at gmail dot com, type it, or say cancel.' if lang=='en' else 'पूरा ईमेल समझ नहीं आया। कृपया दोबारा बोलें, टाइप करें या cancel कहें।')
            draft['email']=address
            return ask('email-confirm',payment_email.confirm_prompt(address,lang),emailPreview=address)
        if stage=='email-confirm':
            if not email_yes:
                draft['counter']=counter
                return ask(stage,'Please say yes to confirm this email address, or give the correct address.',emailPreview=draft['email'])
            draft['feedback']='feedback' in value
            if draft.get('counter'):
                return reserve(c,draft,True)
        if counter:
            return reserve(c,draft,True)
        if stage=='checkout' and (online_choice or yes):
            if not checkout.enabled():
                return ask('checkout','Online payments are unavailable. Say pay at reception or cancel.')
            return reserve(c,draft,False)
        amount=min(500,draft.get('fee') or draft.get('total') or 0)
        return ask('checkout',f'Would you like an online deposit link for {amount} rupees by email, or will you pay at reception?' if lang=='en' else f'{amount} रुपये का लिंक ईमेल पर भेजूँ? ऑनलाइन या रिसेप्शन कहें।')

    def reserve(c,d,counter):
        start=d.get('start') or d.get('arrival')
        if not counter and d.get('service') and start<=time.time()+1030:
            d['step']='checkout'
            c.update('booking_calls',{'state':json.dumps(d)},{'session':sid})
            return booking.result('Too close to arrival for an online link. Say pay at reception or cancel.',step='checkout')
        d['step']='confirm'
        result=(services.route(c,sid,d,'confirm') if 'service' in d
                else booking.advance(c,sid,d,'confirm'))
        ref=result.get('booking')
        if not ref:return result
        active=services.existing(c,ref)
        checkout.prepare(c,owner,ref,active,result)
        if not result.get('deposit'):
            raise ValueError('Cannot price reservation')
        contact=dict(notify_email=d['email'],survey_opt_in='yes' if d.get('feedback') else None)
        if counter:
            contact.update(preference='Reception')
        else:
            table={'Doctor':'appointments','Bed':'bookings','Lab':'labs','Ambulance':'trips'}[active['service']]
            if not c.update(table,{'status':'Awaiting payment'},{'id':ref}).rowcount:
                raise ValueError('Reservation unavailable')
            deadline=min(int(time.time())+max(960,min(3600,int(os.getenv('PAYMENT_HOLD_SECONDS','1800')))),start-60 if d.get('service') else start+86400*d['days'])
            contact.update(preference='Email',booking_state='held',hold_until=deadline)
            durable_jobs.enqueue(c,'expire_hold',f'{ref}:{deadline}',{'reference':ref},deadline)
        c.update('desk_payments',contact,{'reference':ref,'token':owner})
        if mailbox and active['service'] in ('Doctor','Lab'):
            import reminders
            reminders.mailbox(mailbox)
            c.insert('reminder_inboxes',dict(id=mailbox+':'+ref,mailbox=mailbox,reference=ref),ignore=True)
        note=' This is a scheduled ambulance simulation. No vehicle was dispatched.' if active['service']=='Ambulance' else ''
        if counter:
            notifications.enqueue_due(c)
            return booking.result(f'{ref} confirmed. Payment is due at reception. Confirmation email queued.'+note,
                                  booking=ref,state='Pay at reception',receptionReference=ref)
        job=durable_jobs.enqueue(c,'create_email_link',ref,dict(owner=owner,reference=ref))
        return booking.result('Your slot is held pending payment.'+note,holdUntil=deadline,
                              linkReference=ref,amount=result['deposit'],job=job,deliveryState='queued')

    answer=care.transact(save)
    job=answer.pop('job',None)
    if job:
        try:
            durable_jobs.run_specific(job)
            with care.connect(readonly=True) as c:
                p=checkout.get(c,answer['linkReference'],owner)
            if p['link_url']:
                answer.update(link=p['link_url'],holdUntil=p['hold_until'])
                answer['reply']+=' The link is on screen. Email delivery is queued.'
            else:
                answer['reply']+=' Link creation is pending. Check payment status shortly.'
        except Exception:
            answer['reply']+=' Link creation could not be verified. Check payment status before retrying.'
    if (job or answer.get('booking')) and not payment_email.configured():
        answer['reply']+=' Email delivery is currently unavailable.'
    return answer


def create_link(payload):
    import logging
    owner,ref=payload['owner'],payload['reference']
    with care.connect(readonly=True) as c:
        p=checkout.get(c,ref,owner)
        if p['state']!='Pending' or p['booking_state'] not in ('held','awaiting_payment'):
            return
    if owner.startswith('form-REQ-') and p.get('provider_request') and not p.get('link_id') and not p.get('order_id'):
        # A timeout can occur after creation. Recover by exact reference only.
        checkout.recover_form_link(p)
        with care.connect(readonly=True) as c:
            p=checkout.get(c,ref,owner)
    if not (p.get('order_id') and p.get('link_url')):
        checkout.request(owner,dict(action='link',reference=ref))
    job=care.transact(lambda c: notifications.queue_link(c,ref,owner,'Email'),guards=[])
    if owner.startswith('form-REQ-'):
        try:
            durable_jobs.run_specific(job)
        except Exception as exc:
            logging.warning('Form payment link email failed ref=%s cause=%s', ref, type(exc).__name__)
            raise
