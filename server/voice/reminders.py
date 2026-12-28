"""Persistent local patient inbox for doctor and lab appointment reminders.

The browser mailbox is a bearer capability granted only after a successful
verified booking/change. No SMS or other external messages are sent here.
"""
import datetime as dt
import logging
import re
import threading

import care
import services


def setup(c):
    if c.is_mongo:
        return
    c.executescript("""
    CREATE TABLE IF NOT EXISTS reminder_inboxes(
        id TEXT PRIMARY KEY, mailbox TEXT, reference TEXT);
    CREATE INDEX IF NOT EXISTS reminder_mailbox ON reminder_inboxes(mailbox);
    CREATE TABLE IF NOT EXISTS appointment_reminders(
        id TEXT PRIMARY KEY, reference TEXT, start INTEGER, lead INTEGER,
        created INTEGER, response TEXT, responded INTEGER);
    CREATE INDEX IF NOT EXISTS reminder_visit ON appointment_reminders(reference,start);
    """)


def mailbox(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9-]{36}', value):
        raise ValueError('Invalid reminder inbox. Reload the call page.')
    return value


def subscribe(inbox, reference):
    """Called by the API only after the verified booking flow succeeds."""
    mailbox(inbox)
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        old = services.existing(c, reference)
        if not old or old['service'] not in ('Doctor', 'Lab') or not old['mobile']:
            return
        c.insert('reminder_inboxes', dict(id=inbox+':'+reference, mailbox=inbox,
                                        reference=reference), ignore=True)


def attendance(c, reference, start):
    rows = c.select('appointment_reminders', ['response'],
                    dict(reference=reference, start=start)).fetchall()
    return 'Attending' if any(r[0] == 'Confirmed' for r in rows) else 'Awaiting response' if rows else 'Scheduled'


def create(c, reference, start, lead, now):
    c.insert('appointment_reminders', dict(id=f'{reference}:{start}:{lead}',
             reference=reference, start=start, lead=lead, created=now,
             response='Pending', responded=None), ignore=True)


def sync(c, now, references=None):
    """Catch up after restart, choosing the nearest due window for late bookings."""
    if references is None:
        references = {r[0] for r in c.select('reminder_inboxes', ['reference'])}
    for reference in references:
        old = services.existing(c, reference)
        if not old or old['service'] not in ('Doctor', 'Lab'):
            continue
        start = old['original']
        remaining = start-now
        if 0 < remaining <= 86400 and attendance(c, reference, start) != 'Attending':
            create(c, reference, start, 7200 if remaining <= 7200 else 86400, now)


def inbox(inbox_id):
    mailbox(inbox_id)
    now = int(care.now().timestamp())
    def read(c):
        references = {r[0] for r in c.select('reminder_inboxes', ['reference'], {'mailbox': inbox_id})}
        sync(c, now, references)
        items = []
        for reference in references:
            old = services.existing(c, reference)
            if not old or old['original'] <= now:
                continue
            row = c.select('appointment_reminders', where=dict(reference=reference, start=old['original']),
                           order=[('created', -1), ('lead', 1)], limit=1).fetchone()
            if not row:
                continue
            key, _, start, lead, created, response, _ = row
            if old['service'] == 'Doctor':
                name = c.select('doctors', ['name'], {'id': old['resource']}).fetchone()[0]
                label = 'Dr '+name
            else:
                label = old['resource']
            items.append(dict(id=key, reference=reference, service=old['service'], label=label,
                              start=start, created=created, response=response, lead=lead))
        return dict(items=sorted(items, key=lambda r: r['start']), now=now)
    return care.transact(read,guards=[])


def respond(inbox_id, key, action, when=None):
    mailbox(inbox_id)
    if action not in ('confirm', 'reschedule', 'cancel') or not isinstance(key, str):
        raise ValueError('Choose Confirm, Reschedule or Cancel.')
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.select('appointment_reminders', where={'id': key}).fetchone()
        if not row or not c.select('reminder_inboxes', ['1'],
                                  {'mailbox': inbox_id, 'reference': row[1]}).fetchone():
            raise ValueError('Reminder not found in this inbox.')
        _, reference, start, _, _, _, _ = row
        old = services.existing(c, reference)
        now = int(care.now().timestamp())
        if not old or old['original'] != start or start <= now:
            raise ValueError('This appointment changed or has already started. Refresh your reminders.')
        if action == 'confirm':
            c.update('appointment_reminders', {'response': 'Confirmed', 'responded': now},
                     {'reference': reference, 'start': start})
            return dict(message=f'{reference}: attendance confirmed. Reception has your response.')
        change = dict(old, key=reference, action=action)
        if action == 'reschedule':
            try:
                t = int(dt.datetime.strptime(when, '%Y-%m-%dT%H:%M').replace(tzinfo=care.now().tzinfo).timestamp())
            except (ValueError, TypeError):
                raise ValueError('Choose a valid date and time in IST.') from None
            change['start'] = t
            if t <= now or not services.available(c, change, t):
                raise ValueError('That slot is unavailable. Your original appointment is unchanged.')
        if not services.apply(c, change):
            raise ValueError('The appointment changed. Refresh before trying again.')
        c.update('appointment_reminders', {'response': 'Rescheduled' if action == 'reschedule' else 'Cancelled',
                 'responded': now}, {'reference': reference, 'start': start})
        return dict(message=f'{reference} rescheduled to {services.when(change["start"])} IST.'
                    if action == 'reschedule' else f'{reference} cancelled.')


def reception(c, schedule):
    linked = {r[0] for r in c.select('reminder_inboxes', ['reference'])}
    for visit in schedule:
        if visit.get('service') in ('Doctor', 'Lab'):
            visit['reminder'] = attendance(c, visit['id'], visit['arrival']) if visit['id'] in linked else 'No patient inbox'


def send_now(reference):
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        old = services.existing(c, reference)
        now = int(care.now().timestamp())
        if not old or old['service'] not in ('Doctor', 'Lab') or old['original'] <= now:
            return 'Only future doctor or lab visits can receive reminders.'
        if not c.select('reminder_inboxes', ['1'], {'reference': reference}).fetchone():
            return 'No patient inbox. Book or verify a change from the call page first.'
        if attendance(c, reference, old['original']) == 'Attending':
            return 'Attendance is already confirmed.'
        create(c, reference, old['original'], 0, now)
        return f'{reference}: reminder available in Caller Phone. No SMS sent.'


def watch():
    while True:
        try:
            with care.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                sync(c, int(care.now().timestamp()))
        except Exception:
            logging.exception('Appointment reminder check failed')
        threading.Event().wait(30)
