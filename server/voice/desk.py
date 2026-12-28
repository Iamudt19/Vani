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
        fields={row[1] for row in c.execute('PRAGMA table_info(desk_handoffs)')}
        for field in ('summary','transfer'):
            if field not in fields:
                c.execute(f'ALTER TABLE desk_handoffs ADD COLUMN {field} TEXT')
        checkout.setup(c)

def token(sid):
    return hashlib.sha256(sid.encode()).hexdigest()[:16]

def call(sid,event):
    if not sid:return
    if event=='end':payment_email.clear(token(sid))
    now=booking.stamp()
    def record_call(c):
        if event=='end':
            c.upsert('desk_calls', {'token': token(sid)}, {'ended': now}, dict(started=now,seen=now))
            try:
                import notifications
                notifications.queue_post_call_summary(c, token(sid))
            except Exception:
                pass
        else:
            c.upsert('desk_calls',{'token':token(sid)},{'seen':now},dict(started=now,ended=None))
    care.transact(record_call,guards=[])

def queue_safety_review(c,tok,now):
    # A queued review never represents a completed clinical transfer.
    if c.select('desk_handoffs',['id'],{'token':tok,'priority':'Urgent','status':{'$ne':'Resolved'}}).fetchone():
        return
    c.insert('desk_handoffs',dict(id=None,token=tok,at=now,department=queues[0],
        priority='Urgent',reason='Safety guidance',owner='Unassigned',status=states[0],
        summary='Safety guidance given during the call. Review urgently. No transfer confirmed.',transfer='Queued'))


def heartbeat(sid):
    if not sid:return
    care.transact(lambda c: c.update('desk_calls', {'seen':booking.stamp()},
                                    {'token':token(sid),'ended':None}), guards=[])


def handoff_summary(c,sid,lang,department,reason):
    """Use known booking facts, never raw transcripts, codes or payment secrets."""
    parts=[f'Reception handoff. {department}. {reason}. Language: {lang}.']
    row=c.select('booking_calls',['state'],{'session':sid,'expires':{'$gt':booking.stamp()}}).fetchone()
    if row:
        draft=json.loads(row[0])
        for field,label in (('service','Service'),('action','Requested action'),('key','Booking reference'),
                            ('label','Requested'),('kind','Bed type'),('bed','Bed'),
                            ('name','Patient'),('age','Age'),('days','Days'),
                            ('pickup','Pickup'),('destination','Destination'),('step','Awaiting')):
            if draft.get(field) is not None:
                parts.append(f'{label}: {str(draft[field])[:80]}.')
        start=draft.get('start') or draft.get('arrival')
        if start:parts.append(f'Requested time: {services.when(start)} IST.')
        if draft.get('mobile'):parts.append(f'Mobile ending {draft["mobile"][-4:]}.')
        parts.append('Booking is unfinished; staff should verify details before submitting. Temporary holds end when the AI call ends.')
    events=c.select('desk_events',['service','stage','reference'],{'token':token(sid)},order=[('id',-1)],limit=5).fetchall()
    references=[]
    for service,stage,reference in events:
        if reference and not reference.startswith('H-') and reference not in references:
            references.append(reference)
            active=services.existing(c,reference)
            parts.append(f'Booking {reference}: {active.get("status","Confirmed") if active else "Cancelled"}.')
            if active:
                parts.append(f'Service: {active["service"]}. Resource: {active["resource"]}. Time: {services.when(active["original"])} IST.')
        elif not row and service not in queues and service!='General' and len(parts)==1:
            parts.append(f'Recent topic: {service}. Stage: {stage}.')
    if len(parts)==1:parts.append('No booking details collected yet.')
    return ' '.join(parts)[:1600]


def transfer_outcome(sid,reference,outcome):
    allowed={'Ringing','Connected','No answer','Busy','Unavailable','Cancelled','Failed'}
    if not sid or not re.fullmatch(r'H-[0-9]+',str(reference)) or outcome not in allowed:raise ValueError
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        where={'id':int(reference[2:]),'token':token(sid)}
        row=c.select('desk_handoffs',['transfer','status','owner'],where).fetchone()
        if not row:raise ValueError
        current=row[0]
        if current==outcome or current=='Connected':return
        if current not in ('Preparing','Ringing'):raise ValueError
        update={'transfer':outcome}
        if outcome=='Connected' and row[1] in ('Needs review','Ready to call'):
            update['status']='In progress'
            if row[2]=='Unassigned':update['owner']='Reception'
        c.update('desk_handoffs',update,where)


def route(sid,q,lang,*,payments=True,live_transfer=False,draft_loaded=False,draft_row=None):
    red=checker.check_sync(q)
    import language
    normalized=language.normalize(q,'') if lang!='en' else q
    explicit=re.sub(r'non[ -]?emergency|not an emergency', '', normalized, flags=re.I)
    urgent=red.matched or bool(re.search(r'(urgent|emergency) ambulance|ambulance (immediately|asap)|^(an |its an |it.s an )?emergency[.!]?$|आपातकालीन एम्बुलेंस',explicit,re.I))
    if urgent and normalized.lower().strip(' .!')=='emergency':
        if draft_loaded:
            current=draft_row
        else:
            with care.connect(readonly=True) as c:
                current=c.select('booking_calls', ['state'], where={'session': {'$eq': sid}}).fetchone()
        if current and json.loads(current[0])['step']=='type' and not red.matched:
            urgent=False
    if not urgent:
        import request_control
        cancelled = request_control.cancel_request(sid, q, fallback_to_management=True)
        if cancelled:
            return language.translate(cancelled, lang)
        if draft_loaded:
            active=draft_row
        else:
            with care.connect(readonly=True) as c:
                active=c.select('booking_calls',['state'],{'session':sid,'expires':{'$gt':booking.stamp()}}).fetchone()
        active_step=(json.loads(active[0]).get('step'),) if active else None
        staff_request=re.search(r'\b(human|receptionist|staff|transfer|connect|speak|talk)\b|रिसेप्शनिस्ट|बात',q,re.I)
        if active_step and active_step[0]=='confirm' and not staff_request and re.search(r'\b(pay|payment|paid|reception|link)\b|भुगतान|रिसेप्शन',q,re.I):
            return booking.result('No payment is needed to confirm. After booking, you can choose a payment link or pay at reception. Shall I confirm the booking?' if lang=='en' else 'बुकिंग के बाद लिंक या रिसेप्शन पर भुगतान कर सकते हैं। क्या बुकिंग पक्की करूँ?',step='confirm')
        # Fast-path: skip payment DB lookups when there is no draft and the query
        # is clearly not about payments or emails.
        ql=q.lower()
        maybe_payment=bool(re.search(r'\b(pay|payment|paid|deposit|link|email|e-?mail|mail|whatsapp|sms|reception|counter|cash|resend|bhugtan|paisa|paise)\b|@|पेमेंट|भुगतान|रिसेप्शन|ईमेल|लिंक',ql))
        if payments and not active_step and not maybe_payment:
            with payment_email.lock:
                maybe_payment=token(sid) in payment_email.pending
        # During an active booking draft before checkout, don't let a casual mention
        # of "pay" (e.g. "I will try to pay for two days, tomorrow at 10AM") hijack
        # the turn into "There is no deposit for this call yet."
        active_obj=json.loads(active[0]) if active else None
        in_booking_intake=bool(active_obj and active_obj.get('step') in ('type','arrival','days','name','age','mobile','date','time'))
        has_booking_details=bool(in_booking_intake and (
            active_obj.get('service','Bed')=='Bed' and booking._extract_bed_slots(ql)
        ))
        payment_status_query=bool(re.search(r'\b(payment status|already paid|i paid|have paid|deposit status|resend(?: payment| the)? link|send(?: me)?(?: the)?(?: payment)? link)\b',ql))
        answer=((None if (active_step or not maybe_payment) else payment_email.route(token(sid),q,lang,sid))
                or (payment_question(sid,q,lang) if (maybe_payment and (not has_booking_details or payment_status_query)) else None)) if payments else None
        if answer:return answer
    if not urgent and not re.search(r'\b(human|receptionist|talk to a person|call ?back|billing help|pre.approval|(?:speak|talk|transfer|connect).{0,24}(?:billing|diagnostics|on.call|triage|nurse|lab)|speak to staff|transfer me|(?:speak|talk|connect|transfer).{0,30}(?:reception|person|staff))\b|इंसान से|रिसेप्शनिस्ट|रिसेप्शन.{0,15}बात|reception se baat',q,re.I):
        return None
    if not sid:return booking.result('Start a call before requesting staff.')
    dept=queues[0] if urgent else next((name for pattern,name in [
        ('bill|payment|insurance|approval',queues[1]),('lab|test|diagnostic',queues[2]),
        ('on.call',queues[4]),('nurse|triage',queues[0])] if re.search(pattern,q,re.I)),queues[3])
    if not urgent and dept==queues[3]:
        import public_api
        if public_api.is_after_hours():dept=queues[4]
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.select('desk_handoffs', ['id'], where={'$and': [{'$and': [{'$and': [{'token': {'$eq': token(sid)}}, {'department': {'$eq': dept}}]}, {'priority': {'$eq': 'Urgent' if urgent else 'Normal'}}]}, {'status': {'$ne': 'Resolved'}}]}).fetchone()
        reason=red.category or ('Urgent request' if urgent else 'Caller requested staff')
        summary=handoff_summary(c,sid,lang,dept,reason)
        key=row[0] if row else c.insert('desk_handoffs', {'id': None, 'token': token(sid), 'at': booking.stamp(), 'department': dept, 'reason': reason, 'priority': 'Urgent' if urgent else 'Normal', 'owner': 'Unassigned', 'status': states[0]}).lastrowid
        transfer=c.select('desk_handoffs',['transfer'],{'id':key}).fetchone()[0]
        # Emergency guidance takes precedence over the reception demo line.
        connect=live_transfer and not urgent and not re.search(r'call ?back',q,re.I)
        duplicate=connect and transfer in ('Preparing','Ringing','Connected')
        if not duplicate:
            transfer='Preparing' if connect else 'Queued'
            c.update('desk_handoffs',{'summary':summary,'transfer':transfer},{'id':key})
        if urgent: booking.cancel(c,sid)
        draft=c.select('booking_calls', ['state'], where={'session': {'$eq': sid}}).fetchone()
    msg='This demo cannot provide emergency assistance. Call 112 for emergency services in India now. Do not wait for registration, an appointment or a callback.' if urgent else f'Request recorded for {dept} with a summary for staff. Your request reference is H-{key}. This is a staff queue entry, not a live transfer or a scheduled callback. Please use the hospital\'s official contact details to reach reception directly.'
    if lang!='en':
        msg='यह डेमो आपातकालीन मदद नहीं भेज सकता। भारत में आपातकालीन सहायता के लिए अभी 112 पर कॉल करें। पंजीकरण, अपॉइंटमेंट या कॉलबैक का इंतज़ार न करें।' if urgent else f'स्टाफ के लिए सारांश के साथ अनुरोध दर्ज है। अनुरोध संख्या H-{key} है। यह लाइव ट्रांसफर या तय कॉलबैक नहीं है। रिसेप्शन से सीधे बात करने के लिए अस्पताल के आधिकारिक संपर्क विवरण का उपयोग करें।'
    if connect:
        msg=('Your reception transfer is already in progress.' if duplicate else 'Please hold while I connect you to reception. Staff will hear a summary before you are connected.') if lang=='en' else ('आपका ट्रांसफर जारी है।' if duplicate else 'कृपया प्रतीक्षा करें। मैं रिसेप्शन से जोड़ रही हूँ। स्टाफ को पहले आपकी जानकारी का सारांश सुनाया जाएगा।')
    result=booking.result(msg,handoff=f'H-{key}',department=dept,safety=urgent)
    if connect and not duplicate:result['transfer']=dict(reference=f'H-{key}',summary=summary,status='Preparing')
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
    handoffs=rows('desk_handoffs',['id','token','at','department','reason','priority','owner','status','summary','transfer'],[('id',-1)])
    for row in handoffs:row['session']=row.pop('token')[:8]
    latest={}
    turns={}
    all_events=rows('desk_events',['id','token','at','language','service','stage','source','reference','latency'],[('id',-1)])
    for row in all_events:
        owner=row['token']
        turns[owner]=turns.get(owner,0)+1
        latest.setdefault(owner,row)
    reviews=list(latest.values())[:80]
    for row in reviews:
        owner=row.pop('token')
        row.pop('id')
        row.update(session=owner[:8],turns=turns[owner])
    # 7-day aggregated call quality metrics
    week_start=today-6*86400
    week_calls=rows('desk_calls',['started','seen','ended'])
    recent_calls=[r for r in week_calls if (r.get('started') or 0)>=week_start]
    durations=[max(1,int((r['ended'] or r['seen'] or r['started'])-r['started']))
               for r in recent_calls if r.get('started')]
    avg_duration=round(sum(durations)/len(durations)) if durations else 0
    week_handoffs=[h for h in handoffs if (h.get('at') or 0)>=week_start]
    days=[]
    by_day={}
    for offset in range(6,-1,-1):
        day_dt=care.now()-dt.timedelta(days=offset)
        key=day_dt.strftime('%Y-%m-%d')
        entry={'day':day_dt.strftime('%a'),'date':key,'Booking':0,'General':0,'Safety':0,'Payment':0}
        by_day[key]=entry
        days.append(entry)
    reason_counts={'Book or reschedule':0,'Doctor availability':0,'Lab & diagnostics':0,'Directions & timings':0,'Billing / payments':0,'Safety / triage':0}
    for ev in all_events:
        at=ev.get('at') or 0
        if at<week_start:continue
        dkey=services.local(at).strftime('%Y-%m-%d')
        svc=str(ev.get('service') or 'General')
        bucket='Safety' if svc=='Triage nurse line' else ('Payment' if svc in ('Payment','Billing desk') else ('Booking' if svc in ('Bed','Doctor','Lab','Ambulance','Manage') else 'General'))
        if dkey in by_day:by_day[dkey][bucket]+=1
        if svc in ('Bed','Doctor','Ambulance','Manage'):reason_counts['Book or reschedule']+=1
        elif svc in ('Lab','Diagnostics'):reason_counts['Lab & diagnostics']+=1
        elif svc in ('Payment','Billing desk'):reason_counts['Billing / payments']+=1
        elif svc=='Triage nurse line':reason_counts['Safety / triage']+=1
        elif str(ev.get('stage') or '').lower().startswith('answer'):reason_counts['Directions & timings']+=1
        else:reason_counts['Doctor availability']+=1
    top_reasons=[{'reason':k,'count':v} for k,v in sorted(reason_counts.items(),key=lambda item:-item[1])]
    quality=dict(
        calls_answered=len(recent_calls),
        handoffs_total=len(week_handoffs),
        handoffs_urgent=sum(1 for h in week_handoffs if h.get('priority')=='Urgent'),
        avg_call_duration_s=avg_duration,
        volume_by_day=days,
        top_reasons=top_reasons,
    )
    live_cutoff=booking.stamp()-75
    live_rows=c.select('desk_calls',['token','started','seen'],where={'$and':[{'ended':{'$eq':None}},{'seen':{'$gt':live_cutoff}}]},order=[('seen',-1)]).fetchall()
    import sentiment
    active_calls=[]
    for tok,started,seen in live_rows:
        last_ev=latest.get(tok)
        radar=sentiment.snapshot(tok[:8])
        active_calls.append(dict(
            session=tok[:8],
            started=started,
            seen=seen,
            duration_s=max(1,int((seen or started)-started)) if started else 0,
            turns=turns.get(tok,0),
            service=(last_ev or {}).get('service','General'),
            stage=(last_ev or {}).get('stage','Connected'),
            language=(last_ev or {}).get('language','en'),
            reference=(last_ev or {}).get('reference') or '',
            sentiment=radar,
        ))
    sev_rank={'red':0,'amber':1,'normal':2}
    active_calls.sort(key=lambda x:(sev_rank.get(x['sentiment']['level'],2),-(x['seen'] or 0)))
    return dict(hourly=counts,median=round(statistics.median(lat)) if lat else None,
        live=len(active_calls),active_calls=active_calls,
        handoffs=handoffs,reviews=reviews,quality=quality,
        payments=rows('desk_payments',['reference','amount','state','preference']),
        queues=queues,states=states,razorpay=checkout.enabled())


def recover_dropped_call(sid):
    """Create a prioritized callback ticket if a call drops mid-booking.

    Must run BEFORE booking.end(sid) deletes the booking_calls draft.
    Deduplicates per session token so repeated disconnects never spam tickets.
    """
    if not sid:
        return None
    tok=token(sid)
    now=booking.stamp()
    import public_api
    after_hours=public_api.is_after_hours()
    def write(c):
        row=c.select('booking_calls',['state','expires'],{'session':sid}).fetchone()
        if not row or (row[1] is not None and row[1]<=now):
            return None
        try:
            draft=json.loads(row[0]) if isinstance(row[0],str) else dict(row[0] or {})
        except Exception:
            return None
        step=str(draft.get('step') or '')
        if not step or step=='done':
            return None
        existing=c.select('desk_handoffs',['id'],{'token':tok,'transfer':'Callback','status':{'$ne':'Resolved'}},limit=1).fetchone()
        if existing:
            return existing[0]
        dept='Billing desk' if step in ('email','email-confirm','payment-choice','checkout') else 'OPD front desk'
        if draft.get('kind') in ('ICU','Emergency'):
            priority='Urgent'
        elif step in ('otp','confirm','email','email-confirm','payment-choice','checkout') or after_hours:
            priority='High'
        else:
            priority='Normal'
        parts=[f"Dropped mid-booking at step: {step}.", f"Service: {draft.get('service','Bed')}."]
        for field,label in (('kind','Bed type'),('bed','Bed'),('name','Patient'),('age','Age'),('days','Days'),('pickup','Pickup'),('destination','Destination')):
            if draft.get(field) is not None:
                parts.append(f"{label}: {str(draft[field])[:60]}.")
        start=draft.get('start') or draft.get('arrival')
        if start:
            parts.append(f"Requested time: {services.when(start)} IST.")
        if draft.get('mobile'):
            parts.append(f"Mobile ending {str(draft['mobile'])[-4:]}.")
        if after_hours:
            parts.append('Call occurred after OPD hours — prioritize morning callback.')
        parts.append('Temporary holds are released on disconnect; confirm availability before re-booking.')
        reason=f"Dropped mid-booking ({step})"
        return c.insert('desk_handoffs',{
            'id':None,'token':tok,'at':now,'department':dept,'reason':reason,
            'priority':priority,'owner':'Unassigned','status':'Ready to call',
            'summary':' '.join(parts)[:1600],'transfer':'Callback',
        }).lastrowid
    try:
        return care.transact(write,guards=[])
    except Exception:
        return None

def manual(d):
    op=d['action']
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if op in ('appointment','maintenance'):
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
                       else 'Payment is pending. Your slot is temporarily held while awaiting online payment.'
                       if result.get('booking_state') in ('held','awaiting_payment')
                       else 'Payment is still pending. Your reservation is saved; you can choose online payment or pay at reception.')
            elif result['state']=='Expired':reply=result['message']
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
