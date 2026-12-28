"""Read-only dashboard summaries. Never select patient or session identifiers."""
from collections import Counter
from datetime import datetime
import hashlib
import os
import statistics

import booking
import care


def history(page):
    import desk
    now=booking.stamp()
    with care.connect(readonly=True) as c:
        rows=c.select('desk_calls',['token','started','seen','ended'],
                      order=[('started',-1),('token',1)],limit=21,offset=page*20).fetchall()
        calls={}
        for token,start,seen,end in rows[:20]:
            calls[token]=dict(callRef=call_ref(token),started=start,
                duration=max(0,(end or seen or start)-start),
                state='Ended' if end else 'Live' if seen>now-75 else 'Inactive',events=[],handoffs=[])
        if calls:
            where={'token':{'$in':list(calls)}}
            for token,at,service,stage,ms,lang in c.select('desk_events',
                    ['token','at','service','stage','latency','language'],where,order=[('id',1)]):
                calls[token]['events'].append(dict(at=at,category=category_of(service),
                    action=action_of(stage),ms=ms if isinstance(ms,(int,float)) else None,
                    language=lang if lang in ('en','hi','kn','hinglish') else 'other'))
            for token,at,dept,status in c.select('desk_handoffs',['token','at','department','status'],where):
                calls[token]['handoffs'].append(dict(at=at,queue=dept if dept in desk.queues else 'Reception',
                    status=status if status in desk.states else 'Unknown'))
    return dict(calls=list(calls.values()),more=len(rows)>20)


def call_ref(token):
    return hashlib.sha256(('public-call:'+str(token)).encode()).hexdigest()[:10]


def category_of(value):
    return {'doctor':'Doctor appointments','doctors':'Doctor appointments','lab':'Lab tests','labs':'Lab tests',
            'bed':'Beds','beds':'Beds','ambulance':'Ambulance','payment':'Payments'}.get(
                str(value or '').strip().lower(),'General information')


def action_of(stage):
    return {'doctor':'Choosing doctor','time':'Choosing time','arrival':'Arrival time','confirm':'Review details',
            'email':'Email requested','email-confirm':'Confirm email','otp':'Verification requested',
            'name':'Patient details','mobile':'Contact details','checkout':'Payment choice',
            'staff request':'Reception requested','booking updated':'Booking updated','cancelled':'Cancelled',
            'safety guidance':'Safety guidance','payment received':'Payment received',
            'payment pending':'Payment pending'}.get(str(stage or '').lower(),'Answer')


def live_activity(c, live, now):
    recent = {}
    for token, service, stage, lang, at, ms in c.select('desk_events', ['token','service','stage','language','at','latency'],
            {'token': {'$in': [row[0] for row in live[:100]]}}, order=[('id', -1)], limit=1000):
        if token not in recent:
            category = category_of(service)
            step = str(stage or '').lower()
            status = ('Confirming details' if step in ('name','mobile','otp','confirm','arrival','email','email-confirm','checkout','payment-choice')
                      else 'With reception' if step == 'staff request' else 'Booking updated' if step == 'booking updated' else 'Answering')
            language = lang if lang in ('en','hi','kn','hinglish') else 'other'
            recent[token] = (category, status, language, at, ms)
    activity = []
    for token, started, seen in live[:100]:
        category, status, lang, at, ms = recent.get(token, ('General information','Answering','other',None,None))
        activity.append(dict(callRef=call_ref(token),
                             category=category,status=status,language=lang,lastTurnAt=at,lastSeen=seen,
                             responseMs=ms if isinstance(ms,(int,float)) and ms>=0 else None,
                             durationSeconds=max(0,now-int(started or now))))
    return activity


def live_snapshot():
    now = booking.stamp()
    with care.connect(readonly=True) as c:
        live = c.select('desk_calls', ['token','started','seen'], {'ended':None,'seen':{'$gt':now-75}},
                        order=[('seen',-1)]).fetchall()
        return dict(now=now, live=len(live), activity=live_activity(c,live,now))


def snapshot():
    now = booking.stamp()
    today = care.now().date().isoformat()
    midnight = int(care.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    with care.connect(readonly=True) as c:
        live = c.select('desk_calls', ['token', 'started', 'seen'], {'ended': None, 'seen': {'$gt': now-75}},
                        order=[('seen', -1)]).fetchall()
        calls = c.select('desk_calls', ['started'], {'started': {'$gte': midnight}}).fetchall()
        events = c.select('desk_events', ['at', 'latency', 'service', 'stage'], {'at': {'$gte': midnight}}).fetchall()
        latency = [v for _, v, _, _ in events if isinstance(v, (int, float)) and v >= 0]
        hourly = [0] * 24
        reasons = Counter()
        for at, _, service, stage in events:
            if isinstance(at, (int, float)):
                hourly[datetime.fromtimestamp(at, care.now().tzinfo).hour] += 1
            # Only fixed categories leave the server, never free text or identifiers.
            category = str(service or '').strip().lower()
            label = {'doctor':'Doctor appointments', 'bed':'Beds', 'lab':'Lab tests',
                     'ambulance':'Ambulance', 'payment':'Payments'}.get(category, 'General information')
            reasons[label] += 1
        activity = live_activity(c, live, now)
        handoffs = c.select('desk_handoffs', ['priority','department','status'], {'status': {'$ne': 'Resolved'}}).fetchall()
        allowed_queues = ('Triage nurse line','Billing desk','Diagnostics','OPD front desk','On-call team')
        queues = [dict(name=q, count=sum(d == q for _, d, _ in handoffs),
                       urgent=sum(d == q and p == 'Urgent' for p, d, _ in handoffs)) for q in allowed_queues]
        beds = Counter((kind, status) for kind, status in c.select('beds', ['type', 'status']))
        doctors = [dict(name=n, specialty=s, weekdays=w, start=a, end=b, fee=f)
                   for n,s,w,a,b,f in c.select('doctors', ['name','specialty','weekdays','start','end','fee'])]
        departments = [dict(name=n, hours=h) for n,h in c.select('departments', ['name','hours'])]
        services = [dict(name=n, fee=f) for n,f in c.select('services', ['name','rupees'])]
        upcoming = {
            'Bed': c.select('bookings', ['count(*)'], {'status': {'$in': ['Reserved','Admitted','Pending approval','On Hold']}, 'departure': {'$gt': now}}).fetchone()[0],
            'Doctor': c.select('appointments', ['count(*)'], {'status': 'Confirmed', 'date': {'$gte': today}}).fetchone()[0],
            'Lab': c.select('labs', ['count(*)'], {'status': 'Confirmed', 'start': {'$gte': now}}).fetchone()[0],
            'Ambulance': c.select('trips', ['count(*)'], {'status': 'Confirmed', 'start': {'$gte': now}}).fetchone()[0],
        }
    return dict(now=now, live=len(live), callsToday=len(calls), turnsToday=len(events),
                medianMs=round(statistics.median(latency)) if latency else None,
                p95Ms=round(sorted(latency)[max(0, (95*len(latency)+99)//100-1)]) if latency else None,
                openRequests=len(handoffs), urgentRequests=sum(p == 'Urgent' for p, _, _ in handoffs), queues=queues,
                beds=[dict(type=k, status=s, count=n) for (k,s),n in sorted(beds.items())],
                doctors=doctors, departments=departments, services=services, upcoming=upcoming,
                hourly=hourly, reasons=[dict(name=k,count=v) for k,v in reasons.most_common()], activity=activity,
                twilioConfigured=bool(all(os.getenv('TWILIO_'+k) for k in ('ACCOUNT_SID','AUTH_TOKEN','PHONE_NUMBER'))))
