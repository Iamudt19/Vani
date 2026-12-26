"""Public checkout after mobile verification. Never call providers in a transaction."""
import json
import os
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
    counter = value in ('counter', 'pay at reception', 'reception', 'pay at counter',
                        'pay at the counter', 'cash', 'रिसेप्शन', 'रिसेप्शन पर भुगतान')
    yes = value in ('confirm', 'confirm it', 'yes', 'yes please', 'yes confirm',
                    'yes confirm it', 'yes book it', 'i confirm', 'confirm booking',
                    'yes with feedback', 'हाँ', 'हां', 'haan', 'send', 'send it')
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

        if stage=='confirm' and not (yes or counter or value in ('online','pay online')):
            return ask('confirm',draft.get('prompt','Confirm the details to continue or say cancel.'))
        if stage=='confirm' or value in ('change email','edit email','no'):
            draft.pop('email',None)
            draft['counter']=counter
            return ask('email','What email address should receive your payment link or counter confirmation? You can type it or say it.' if lang=='en' else 'पेमेंट लिंक या बुकिंग की पुष्टि के लिए ईमेल बताएं या टाइप करें।')
        if stage=='email' or (stage=='email-confirm' and not yes and not counter):
            address=payment_email.address(question)
            if not address:
                return ask('email','Please type the complete email address or say cancel.')
            draft['email']=address
            return ask('email-confirm','Check the address on screen. Say yes if correct, or give the correct address.' if lang=='en' else 'स्क्रीन पर ईमेल देखें। सही है तो हाँ कहें या सही ईमेल बताएं।',emailPreview=address)
        if stage=='email-confirm':
            if not yes:
                draft['counter']=counter
                return ask(stage,'Please confirm this email address first.',emailPreview=draft['email'])
            draft['feedback']=value=='yes with feedback'
            if draft.get('counter'):
                return reserve(c,draft,True)
        if counter:
            return reserve(c,draft,True)
        if stage=='checkout' and value in ('online','pay online','email me the link','email link','send payment link','ऑनलाइन'):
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
    owner,ref=payload['owner'],payload['reference']
    with care.connect(readonly=True) as c:
        p=checkout.get(c,ref,owner)
        if p['state']!='Pending' or p['booking_state'] not in ('held','awaiting_payment'):
            return
    checkout.request(owner,dict(action='link',reference=ref))
    care.transact(lambda c: notifications.queue_link(c,ref,owner,'Email'),guards=[])
