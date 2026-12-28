"""Read-only dashboard summaries. Never select patient or session identifiers."""
from collections import Counter
import statistics

import booking
import care


def snapshot():
    now = booking.stamp()
    today = care.now().date().isoformat()
    midnight = int(care.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    with care.connect(readonly=True) as c:
        live = c.select('desk_calls', ['1'], {'ended': None, 'seen': {'$gt': now-75}}).fetchall()
        calls = c.select('desk_calls', ['started'], {'started': {'$gte': midnight}}).fetchall()
        events = c.select('desk_events', ['latency'], {'at': {'$gte': midnight}}).fetchall()
        latency = [v for (v,) in events if isinstance(v, (int, float)) and v >= 0]
        handoffs = c.select('desk_handoffs', ['priority'], {'status': {'$ne': 'Resolved'}}).fetchall()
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
                openRequests=len(handoffs), urgentRequests=sum(p == 'Urgent' for (p,) in handoffs),
                beds=[dict(type=k, status=s, count=n) for (k,s),n in sorted(beds.items())],
                doctors=doctors, departments=departments, services=services, upcoming=upcoming)
