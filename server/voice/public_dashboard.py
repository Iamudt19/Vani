"""Read-only dashboard summaries. Never select patient or session identifiers."""
from collections import Counter
from datetime import datetime
import os
import statistics

import booking
import care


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
        recent = {}
        for token, service, stage in c.select('desk_events', ['token','service','stage'],
                {'token': {'$in': [row[0] for row in live[:100]]}}, order=[('id', -1)], limit=1000):
            if token not in recent:
                category = {'doctor':'Doctor appointments', 'bed':'Beds', 'lab':'Lab tests',
                            'ambulance':'Ambulance', 'payment':'Payments'}.get(str(service or '').strip().lower(), 'General information')
                step = str(stage or '').lower()
                status = 'Booking in progress' if step in ('name','mobile','otp','confirm','arrival','booking updated') else 'With reception' if step == 'staff request' else 'Answering'
                recent[token] = (category, status)
        activity = [dict(category=recent.get(token, ('General information','Answering'))[0],
                         status=recent.get(token, ('General information','Answering'))[1],
                         durationSeconds=max(0, now-int(started or now))) for token, started, _ in live[:100]]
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
