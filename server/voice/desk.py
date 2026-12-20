"""Frontdesk operations over the same database as the call workflows."""
import datetime as dt
import json
import hashlib
import os
import re
import statistics
import sys
from pathlib import Path

import booking
import care
import services

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from server.safety import DeterministicSafetyChecker
import checkout, delivery, payment_email

checker = DeterministicSafetyChecker()
queues = ['Triage nurse line','Billing desk','Diagnostics','OPD front desk','On-call team']
states = ['Needs review','Ready to call','In progress','Resolved']

def setup():
    with care.connect() as c:
        if c.is_mongo: return
        c.executescript("""
        CREATE TABLE IF NOT EXISTS desk_calls(
          token TEXT PRIMARY KEY, started INTEGER, seen INTEGER, ended INTEGER);
        CREATE TABLE IF NOT EXISTS desk_events(
          id INTEGER PRIMARY KEY, token TEXT, at INTEGER, language TEXT,
          service TEXT, stage TEXT, source TEXT, reference TEXT, latency INTEGER);
        CREATE TABLE IF NOT EXISTS desk_handoffs(
          id INTEGER PRIMARY KEY, token TEXT, at INTEGER, department TEXT, reason TEXT,
          priority TEXT, owner TEXT, status TEXT);
        CREATE TABLE IF NOT EXISTS desk_payments(
          reference TEXT PRIMARY KEY, token TEXT, amount INTEGER, state TEXT, order_id TEXT);
        """)
        checkout.setup(c)

def token(sid):
    return hashlib.sha256(sid.encode()).hexdigest()[:16]

def call(sid,event):
    if not sid:return
    if event=='end':payment_email.clear(token(sid))
    now=booking.stamp()
    with care.connect() as c:
        if event=='end':
            c.update('desk_calls', {'ended': now}, {'token': {'$eq': token(sid)}})
        else:
            c.upsert('desk_calls',{'token':token(sid)},{'seen':now},dict(started=now,ended=None))

def route(sid,q,lang,*,payments=True):
    red=checker.check_sync(q)
    import language
    normalized=language.normalize(q,'') if lang!='en' else q
    explicit=re.sub(r'non[ -]?emergency|not an emergency', '', normalized, flags=re.I)
    urgent=red.matched or bool(re.search(r'(urgent|emergency) ambulance|ambulance (immediately|asap)|^(an |its an |it.s an )?emergency[.!]?$|आपातकालीन एम्बुलेंस',explicit,re.I))
    if urgent and normalized.lower().strip(' .!')=='emergency':
        with care.connect() as c:
            current=c.select('booking_calls', ['state'], where={'session': {'$eq': sid}}).fetchone()
        if current and json.loads(current[0])['step']=='type' and not red.matched:
            urgent=False
    if not urgent:
        with care.connect() as c:
            active=c.select('booking_calls',['state'],{'session':sid,'expires':{'$gt':booking.stamp()}}).fetchone()
            active_step=(json.loads(active[0]).get('step'),) if active else None
        if active_step and active_step[0]=='confirm' and re.search(r'\b(pay|payment|paid|reception|link)\b|भुगतान|रिसेप्शन',q,re.I):
            return booking.result('No payment is needed to confirm. After booking, you can choose a payment link or pay at reception. Shall I confirm the booking?' if lang=='en' else 'बुकिंग के बाद लिंक या रिसेप्शन पर भुगतान कर सकते हैं। क्या बुकिंग पक्की करूँ?',step='confirm')
        answer=((None if active_step else payment_email.route(token(sid),q,lang)) or payment_question(sid,q,lang)) if payments else None
        if answer:return answer
    if not urgent and not re.search(r'\b(human|receptionist|talk to a person|call ?back|billing help|pre.approval|speak to staff|transfer me)\b|इंसान से|रिसेप्शनिस्ट',q,re.I):
        return None
    dept=queues[0] if urgent else next((name for pattern,name in [
        ('bill|payment|insurance|approval',queues[1]),('lab|test|diagnostic',queues[2]),
        ('on.call',queues[4]),('nurse|triage',queues[0])] if re.search(pattern,q,re.I)),queues[3])
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.select('desk_handoffs', ['id'], where={'$and': [{'$and': [{'$and': [{'token': {'$eq': token(sid)}}, {'department': {'$eq': dept}}]}, {'priority': {'$eq': 'Urgent' if urgent else 'Normal'}}]}, {'status': {'$ne': 'Resolved'}}]}).fetchone()
        key=row[0] if row else c.insert('desk_handoffs', {'id': None, 'token': token(sid), 'at': booking.stamp(), 'department': dept, 'reason': red.category or ('Urgent request' if urgent else 'Caller requested staff'), 'priority': 'Urgent' if urgent else 'Normal', 'owner': 'Unassigned', 'status': states[0]}).lastrowid
        if urgent: booking.cancel(c,sid)
        draft=c.select('booking_calls', ['state'], where={'session': {'$eq': sid}}).fetchone()
    msg='This demo cannot provide emergency assistance. Contact local emergency services immediately.' if urgent else f'Request recorded for {dept}. This is a demo. No live transfer or callback will occur.'
    if lang!='en':
        msg='यह डेमो आपातकालीन मदद नहीं भेज सकता। तुरंत स्थानीय आपातकालीन सेवा से संपर्क करें।' if urgent else 'अनुरोध दर्ज है। यह डेमो है। असली कॉल या ट्रांसफर नहीं होगा।'
    result=booking.result(msg,handoff=f'H-{key}',department=dept,safety=urgent)
    if draft:
        d=json.loads(draft[0])
        result.update(step=d['step'],service=d.get('service','Bed'),holdUntil=d.get('expires'))
    return result

def record(sid,lang,r,*,payments=True):
    if not sid:return r
    call(sid,'turn')
    ref=r.get('booking')
    with care.connect() as c:
        active=services.existing(c,ref) if ref else None
        service=r.get('department') or r.get('service') or (active or {}).get('service') or r.get('topic') or 'General'
        stage=r.get('step') or ('Staff request' if r.get('handoff') else 'Booking updated' if ref else 'Answer')
        event=c.insert('desk_events', {'id': None, 'token': token(sid), 'at': booking.stamp(), 'language': lang, 'service': service, 'stage': stage, 'source': r['source'], 'reference': ref or r.get('handoff'), 'latency': None}).lastrowid
        r.update(event=event,context=[service,stage,lang])
        if ref:
            r['state']=active.get('status','Confirmed') if active else 'Cancelled'
            if payments:checkout.prepare(c,token(sid),ref,active,r)
            sms=active and delivery.verified(c,sid,active['mobile'])
    if payments and ref and r.get('deposit') and r['razorpay'] and payment_email.configured():
        prompt=payment_email.offer(token(sid),ref,r['deposit'],lang)
        r.update(step=prompt['step'],service='Payment',reply=r['reply']+' '+prompt['reply'])
    elif payments and ref and r.get('deposit') and sms and r['razorpay']:
        try:
            checkout.link_sms(token(sid),sid,ref)
            r['reply']+=(' A test payment link was submitted by SMS. After paying, ask me to check payment.' if lang=='en' else ' टेस्ट भुगतान लिंक एसएमएस से भेजा गया। भुगतान के बाद पेमेंट स्टेटस पूछें।')
        except Exception:
            r['reply']+=(' Could not send the payment link. Check the caller panel.' if lang=='en' else ' लिंक नहीं भेजा गया। फोन पैनल देखें।')
        with care.connect() as c:
            payment_row=checkout.get(c,ref,token(sid))
            r['link']=payment_row['link_url']
    return r

def console(c):
    today=int(care.now().replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
    counts=[0]*24
    for (t,) in c.select('desk_calls', ['started'], where={'started': {'$gte': today}}):
        counts[services.local(t).hour]+=1
    lat=[r[0] for r in c.select('desk_events', ['latency'], where={'$and': [{'at': {'$gte': today}}, {'latency': {"$ne": None}}]})]
    def rows(table,columns,order=()):
        cur=c.select(table,columns,order=order)
        return [dict(zip([col[0] for col in cur.description],row)) for row in cur]
    handoffs=rows('desk_handoffs',['id','token','at','department','reason','priority','owner','status'],[('id',-1)])
    for row in handoffs:row['session']=row.pop('token')[:8]
    latest={}
    turns={}
    for row in rows('desk_events',['id','token','at','language','service','stage','source','reference','latency'],[('id',-1)]):
        owner=row['token']
        turns[owner]=turns.get(owner,0)+1
        latest.setdefault(owner,row)
    reviews=list(latest.values())[:80]
    for row in reviews:
        owner=row.pop('token')
        row.pop('id')
        row.update(session=owner[:8],turns=turns[owner])
    return dict(hourly=counts,median=round(statistics.median(lat)) if lat else None,
        live=c.select('desk_calls', ['count(*)'], where={'$and': [{'ended': {'$eq': None}}, {'seen': {'$gt': booking.stamp()-75}}]}).fetchone()[0],
        handoffs=handoffs,reviews=reviews,
        payments=rows('desk_payments',['reference','amount','state','preference']),
        queues=queues,states=states,razorpay=checkout.enabled())

def manual(d):
    op=d['action']
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        booking.expire(c)
        if op=='queue':
            if d['status'] not in states or d['department'] not in queues:raise ValueError
            if not c.update('desk_handoffs', {'status': d['status'], 'owner': d['owner'].strip()[:40] or 'Unassigned', 'department': d['department']}, {'id': {'$eq': d['id']}}).rowcount:raise ValueError
            return 'Staff request updated.'
        if op=='fee':
            fee=int(d['fee'])
            if not 0<=fee<=999999 or not c.update('doctors', {'fee': fee}, {'id': {'$eq': d['doctor']}}).rowcount:raise ValueError
            return 'Consultation fee updated.'
        if op in ('appointment','nurse'):
            name=' '.join(d['name'].split())
            if not 2<=len(name)<=60:raise ValueError
        if op=='appointment':
            t=int(dt.datetime.strptime(d['time'],'%Y-%m-%dT%H:%M').replace(tzinfo=care.now().tzinfo).timestamp())
            if not re.fullmatch('[6-9][0-9]{9}',d['mobile']):raise ValueError
            if not c.select('doctors', ['1'], where={'id': {'$eq': d['doctor']}}).fetchone():raise ValueError
            a=dict(start=t,resource=d['doctor'],service='Doctor',action='book',name=name,mobile=d['mobile'])
            if t>booking.stamp() and services.available(c,a,t):
                ref=services.apply(c,a)
                if ref:return ref+' booked for '+services.when(t)+'.'
            return 'Slot unavailable. Choose a future half hour during the doctor’s shift.'
        if op=='nurse':
            if any(r[0].casefold()==name.casefold() for r in c.select('nurses',['name'])):return 'Name already listed.'
            if not d['department'].strip():raise ValueError
            if not care.add_nurse(c,name,d['department'][:40],d['shift']):raise ValueError
            return 'Nurse added.'
        if op=='maintenance':
            key=d['bed']
            row=next((r for r in booking.overview(c) if r[0]==key),None)
            if not row or row[4] not in ('Vacant','Maintenance'):return 'Unavailable. Check occupancy and upcoming bookings.'
            state='Maintenance' if row[4]=='Vacant' else 'Vacant'
            c.update('beds', {'status': state}, {'id': {'$eq': key}})
            return key+' · '+state
        raise ValueError

def payment(sid,d):
    if not sid:raise ValueError()
    if d['action']=='sandbox':
        with care.connect() as c:
            if delivery.real(c,sid):raise ValueError()
    return checkout.request(token(sid),d)


def payment_question(sid,q,lang):
    if re.search('how much|cost|charge|fee|price',q,re.I) and not re.search(r'\b(pay|paid|deposit)\b',q,re.I):return
    if not re.search(r'\b(payment|paid|deposit|pay|bhugtan|paisa|paise)\b|पेमेंट|भुगतान|पैसे',q,re.I):
        return
    if re.search(r'billing help|human|staff|transfer|insurance|approval',q,re.I):return
    with care.connect() as c:
        row=c.select('desk_payments', ['reference'], where={'token': {'$eq': token(sid)}}, order=[('_order', -1)], limit=1).fetchone()
        draft=c.select('booking_calls', ['state'], where={'session': {'$eq': sid}}).fetchone()
    en=lang=='en'
    reply='There is no deposit for this call yet.' if en else 'इस कॉल पर कोई भुगतान नहीं है।'
    extra={}
    if row:
        ref=row[0]
        try:
            result=payment(sid,dict(reference=ref,action='status'))
            reply=result['message']
            if result['paid']:reply=f"{ref}. {result['message']}"
            elif result['state']=='Pending':
                reply=('Payment is pending. You chose to pay at reception.' if result.get('preference')=='Reception'
                       else 'Payment is still pending. Your booking is confirmed. You can use the link or pay at reception.')
            elif result['state']=='Expired':reply='The payment link has expired. You can pay at reception.'
            if result['state']=='Pending' and re.search('how much',q,re.I):
                reply=f"The online deposit is {result['amount']} rupees. You can also pay at reception."
            if not en:
                reply=ref+(f"। आपका {result['amount']} रुपये का टेस्ट भुगतान सत्यापित हो गया है।" if result['paid'] else ' भुगतान अभी बाकी है।')
            if result['paid']:extra.update(paidReference=ref)
            elif result['state']=='Pending' and result.get('preference')=='Reception' and not re.search('resend|send.*link|फिर से',q,re.I):
                extra.update(receptionReference=ref)
            elif result['state']=='Pending' and re.search('resend|send.*link|फिर से',q,re.I):
                if payment_email.configured():return payment_email.start(token(sid),ref,lang)
                checkout.link_sms(token(sid),sid,ref)
                reply='Payment link submitted by SMS.' if en else 'लिंक एसएमएस से भेजा गया।'
                with care.connect() as c:
                    extra.update(link=checkout.get(c,ref,token(sid))['link_url'])
        except Exception:
            reply='I could not verify or resend right now. Please check again in a minute.' if en else 'अभी जाँच नहीं हो सकी। एक मिनट बाद फिर पूछें।'
    if draft:
        d=json.loads(draft[0])
        extra.update(service=d.get('service','Bed'),step=d['step'],holdUntil=d.get('expires'))
    return booking.result(reply,**extra)
