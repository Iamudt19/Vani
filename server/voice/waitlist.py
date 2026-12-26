"""Staff-managed appointment waitlist and persistent, simulated patient alerts.

All transitions run inside the caller's storage transaction. Offers reserve a
slot across both call and staff booking flows; no external messages are sent.
"""
import datetime as dt
import re
import uuid

import care
import labs
import storage

OFFER_TTL = 600


def setup(c):
    if c.is_mongo:
        return
    c.executescript("""
    CREATE TABLE IF NOT EXISTS waitlist(
      id TEXT PRIMARY KEY, service TEXT, resource TEXT, patient TEXT, mobile TEXT,
      earliest INTEGER, latest INTEGER, status TEXT, created INTEGER, booking TEXT);
    CREATE TABLE IF NOT EXISTS waitlist_slots(
      id TEXT PRIMARY KEY, service TEXT, resource TEXT, start INTEGER, source TEXT);
    CREATE TABLE IF NOT EXISTS waitlist_alerts(
      id TEXT PRIMARY KEY, entry TEXT REFERENCES waitlist(id), slot TEXT REFERENCES waitlist_slots(id),
      expires INTEGER, status TEXT, created INTEGER, booking TEXT);
    CREATE INDEX IF NOT EXISTS waitlist_queue ON waitlist(status,created);
    CREATE INDEX IF NOT EXISTS waitlist_offers ON waitlist_alerts(status,expires);
    """)


def rows(c, table, where=None, order=()):
    return [dict(zip(storage.SCHEMA[table], row))
            for row in c.select(table, where=where, order=order)]


def lane(service, resource):
    return labs.TESTS[resource][0] if service == 'Lab' else resource


def held(c, d, start):
    """Expired offers never block availability, even before the next poll."""
    if d['service'] not in ('Doctor', 'Lab'):
        return False
    slots = {s['id']: s for s in rows(c, 'waitlist_slots', {'start': start, 'service': d['service']})}
    if not slots:
        return False
    for alert in rows(c, 'waitlist_alerts', {'status': 'Offered', 'expires': {'$gt': int(care.now().timestamp())}}):
        slot = slots.get(alert['slot'])
        if slot and alert['id'] != d.get('_waitlist_offer') and lane(d['service'], slot['resource']) == lane(d['service'], d['resource']):
            return True
    return False


def release(c, service, resource, start, source):
    """Remember a freed slot even if nobody is waiting yet."""
    if service not in ('Doctor', 'Lab') or start <= care.now().timestamp():
        return
    existing = next((s for s in rows(c, 'waitlist_slots', {'service': service, 'start': start})
                     if lane(service, s['resource']) == lane(service, resource)), None)
    if existing:
        c.update('waitlist_slots', {'source': source}, {'id': existing['id']})
    else:
        c.insert('waitlist_slots', dict(id='SLOT-'+uuid.uuid4().hex, service=service,
                                      resource=resource, start=start, source=source))
    sweep(c)


def sweep(c):
    """Expire stale offers and offer free slots to eligible patients in FIFO order."""
    import services
    now = int(care.now().timestamp())
    if c.is_mongo and not c.select('waitlist',['1'],{'status':{'$in':['Waiting','Offered']}},limit=1).fetchone():
        return
    slots = {s['id']: s for s in rows(c, 'waitlist_slots')}
    entries = {e['id']: e for e in rows(c, 'waitlist')}
    for alert in rows(c, 'waitlist_alerts', {'status': 'Offered'}):
        entry, slot = entries[alert['entry']], slots[alert['slot']]
        candidate = dict(service=entry['service'], resource=entry['resource'], _waitlist_offer=alert['id'])
        status = ('Expired' if alert['expires'] <= now or slot['start'] <= now else
                  'Unavailable' if not services.available(c, candidate, slot['start']) else None)
        if status:
            c.update('waitlist_alerts', {'status': status}, {'id': alert['id']})
            c.update('waitlist', {'status': 'Waiting'}, {'id': entry['id'], 'status': 'Offered'})
    # A complete half-hour appointment must fit within the requested window.
    c.update('waitlist', {'status': 'Expired'}, {'status': 'Waiting', 'latest': {'$lt': now+1800}})
    entries = rows(c, 'waitlist', {'status': 'Waiting'}, [('created', 1), ('_order', 1)])
    previous = {(a['entry'], a['slot']) for a in rows(c, 'waitlist_alerts')}
    for slot in sorted(slots.values(), key=lambda s: s['start']):
        if slot['start'] <= now:
            continue
        for entry in entries:
            if (entry['status'] != 'Waiting' or entry['service'] != slot['service'] or
                    lane(entry['service'], entry['resource']) != lane(slot['service'], slot['resource']) or
                    not entry['earliest'] <= slot['start'] <= entry['latest']-1800 or
                    (entry['id'], slot['id']) in previous):
                continue
            candidate = dict(service=entry['service'], resource=entry['resource'])
            if not services.available(c, candidate, slot['start']):
                break
            c.insert('waitlist_alerts', dict(id='ALERT-'+uuid.uuid4().hex, entry=entry['id'],
                slot=slot['id'], expires=min(now+OFFER_TTL, slot['start']), status='Offered', created=now))
            c.update('waitlist', {'status': 'Offered'}, {'id': entry['id']})
            entry['status'] = 'Offered'
            break


def snapshot(c, *, do_sweep=True):
    import services
    if do_sweep and not getattr(c, 'readonly', False):
        sweep(c)
    slots = {s['id']: s for s in rows(c, 'waitlist_slots')}
    doctors = dict(c.select('doctors', ['id', 'name']))
    resources = [dict(service='Doctor', id=key, label='Dr '+name) for key, name in doctors.items()]
    resources += [dict(service='Lab', id=test, label=test) for test in labs.TESTS]
    entries = rows(c, 'waitlist', order=[('created', 1), ('_order', 1)])
    public = []
    for entry in entries:
        item = {k: v for k, v in entry.items() if k != 'mobile'}
        item['mobileSuffix'] = entry['mobile'][-4:]
        item['label'] = 'Dr '+doctors[entry['resource']] if entry['service'] == 'Doctor' else entry['resource']
        public.append(item)
    by_id = {e['id']: e for e in public}
    alerts = []
    for alert in rows(c, 'waitlist_alerts', order=[('created', -1), ('_order', -1)]):
        slot, entry = slots[alert['slot']], by_id[alert['entry']]
        alerts.append(dict(alert, start=slot['start'], source=slot['source'],
            message=f"{entry['patient']}, an appointment with {entry['label']} is available on "
                    f"{services.when(slot['start'])} IST. Please contact reception before "
                    f"{services.when(alert['expires'])} IST to accept. This is an offer, not a confirmed booking."))
    return dict(entries=public, alerts=alerts, resources=resources, offerMinutes=OFFER_TTL//60)


def parse_time(value):
    if not isinstance(value, str):
        raise ValueError('Choose a valid date and time in IST.')
    try:
        return int(dt.datetime.strptime(value, '%Y-%m-%dT%H:%M').replace(tzinfo=care.now().tzinfo).timestamp())
    except ValueError:
        raise ValueError('Choose a valid date and time in IST.') from None


def action(data):
    import services
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        sweep(c)
        operation = data.get('action')
        if operation == 'Add':
            service, resource = data.get('service'), data.get('resource')
            if service not in ('Doctor', 'Lab') or not isinstance(resource, str):
                raise ValueError('Choose a doctor or lab test.')
            if (service == 'Doctor' and not c.select('doctors', ['1'], {'id': resource}).fetchone()) or (service == 'Lab' and resource not in labs.TESTS):
                raise ValueError('Choose an existing doctor or lab test.')
            patient, mobile = data.get('patient'), data.get('mobile')
            if not isinstance(patient, str) or not 2 <= len(patient.strip()) <= 60:
                raise ValueError('Enter a patient name between 2 and 60 characters.')
            if not isinstance(mobile, str) or not re.fullmatch(r'(?:\+?91)?[6-9][0-9]{9}', mobile):
                raise ValueError('Enter a valid 10-digit Indian mobile number.')
            earliest, latest = parse_time(data.get('earliest')), parse_time(data.get('latest'))
            now = int(care.now().timestamp())
            if earliest <= now or latest-earliest < 1800 or latest > now+90*86400:
                raise ValueError('Choose a future window of at least 30 minutes within the next 90 days.')
            if data.get('consent') is not True:
                raise ValueError('Confirm that the patient agreed to join the waitlist.')
            duplicate = c.select('waitlist', ['id'], dict(service=service, resource=resource,
                mobile=mobile[-10:], status={'$in': ['Waiting', 'Offered']})).fetchone()
            if duplicate:
                return dict(ok=False, message='This patient is already waiting for that service.', id=duplicate[0])
            key = 'WAIT-'+uuid.uuid4().hex[:12].upper()
            c.insert('waitlist', dict(id=key, service=service, resource=resource, patient=patient.strip(),
                mobile=mobile[-10:], earliest=earliest, latest=latest, status='Waiting', created=now))
            sweep(c)
            return dict(ok=True, message=f'{key} added to the waitlist. Alerts are simulated locally.', id=key)
        if not isinstance(data.get('id'), str) or not 1 <= len(data['id']) <= 100:
            raise ValueError('Choose a valid waitlist entry or offer ID.')
        if operation == 'Withdraw':
            key = data.get('id')
            changed = c.update('waitlist', {'status': 'Withdrawn'}, {'id': key, 'status': {'$in': ['Waiting', 'Offered']}}).rowcount
            c.update('waitlist_alerts', {'status': 'Withdrawn'}, {'entry': key, 'status': 'Offered'})
            sweep(c)
            return dict(ok=bool(changed), message='Removed from the waitlist.' if changed else 'Entry is no longer active.')
        if operation not in ('Accept', 'Decline'):
            raise ValueError('Unknown waitlist action.')
        offers = rows(c, 'waitlist_alerts', {'id': data.get('id'), 'status': 'Offered'})
        if not offers:
            return dict(ok=False, message='This offer is no longer available. Refresh the waitlist.')
        alert = offers[0]
        entry = rows(c, 'waitlist', {'id': alert['entry']})[0]
        if operation == 'Decline':
            c.update('waitlist_alerts', {'status': 'Declined'}, {'id': alert['id']})
            c.update('waitlist', {'status': 'Waiting'}, {'id': entry['id']})
            sweep(c)
            return dict(ok=True, message='Offer declined. The patient remains on the waitlist for other slots.')
        slot = rows(c, 'waitlist_slots', {'id': alert['slot']})[0]
        candidate = dict(service=entry['service'], resource=entry['resource'], start=slot['start'],
                         name=entry['patient'], mobile=entry['mobile'], action='book', _waitlist_offer=alert['id'])
        if not services.available(c, candidate, slot['start']):
            return dict(ok=False, message='That slot is no longer available.')
        reference = services.apply(c, candidate)
        if not reference:
            return dict(ok=False, message='That slot is no longer available.')
        c.update('waitlist_alerts', {'status': 'Accepted', 'booking': reference}, {'id': alert['id']})
        c.update('waitlist', {'status': 'Booked', 'booking': reference}, {'id': entry['id']})
        return dict(ok=True, message=f'{reference} confirmed for {entry["patient"]}. Payment at reception.', booking=reference)
