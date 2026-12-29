"""Database outbox with atomic leases; provider calls run after the claim commits.

Delivery is at least once: SMTP/Meta may accept a message immediately before a
worker dies. Deterministic job keys prevent duplicate webhook scheduling, but a
provider without an idempotency API cannot guarantee exactly-once delivery.
"""
import hashlib
import json
import time
import uuid

import care

LEASE_SECONDS = 120
MAX_ATTEMPTS = 12


def setup(c):
    if c.is_mongo:
        return
    c.executescript('''
    CREATE TABLE IF NOT EXISTS durable_jobs(
        id TEXT PRIMARY KEY, kind TEXT, payload TEXT, state TEXT,
        run_at INTEGER, attempts INTEGER, lease_until INTEGER, lease_token TEXT,
        last_error TEXT, created INTEGER, completed INTEGER);
    CREATE INDEX IF NOT EXISTS jobs_ready ON durable_jobs(state,run_at);
    CREATE INDEX IF NOT EXISTS jobs_leases ON durable_jobs(state,lease_until);
    ''')


def enqueue(c, kind, key, payload, run_at=None):
    job_id = hashlib.sha256((kind+':'+str(key)).encode()).hexdigest()
    now = int(time.time())
    c.insert('durable_jobs', dict(id=job_id, kind=kind,
             payload=json.dumps(payload, separators=(',', ':')), state='pending',
             run_at=now if run_at is None else int(run_at), attempts=0,
             lease_until=0, lease_token=None, last_error=None, created=now,
             completed=None), ignore=True)
    return job_id


def claim(now=None, job_id=None):
    now = int(time.time()) if now is None else int(now)
    token = uuid.uuid4().hex
    def transaction(c):
        ready = {'$or': [
            {'state': {'$in': ['pending', 'retry']}, 'run_at': {'$lte': now}},
            {'state': 'running', 'lease_until': {'$lte': now}}]}
        row = c.select('durable_jobs', where={'$and': [ready, {'id': job_id}]} if job_id else ready,
            order=[('run_at', 1)], limit=1).fetchone()
        if not row:
            return
        import storage
        job = dict(zip(storage.SCHEMA['durable_jobs'], row))
        changed = c.update('durable_jobs', dict(state='running',
                lease_token=token, lease_until=now+LEASE_SECONDS,
                attempts=int(job['attempts'] or 0)+1),
                {'id': job['id'], 'state': job['state'],
                 'lease_token': job['lease_token']}).rowcount
        if changed:
            job.update(lease_token=token, attempts=int(job['attempts'] or 0)+1)
            job['payload'] = json.loads(job['payload'])
            return job
    return care.transact(transaction, guards=[])


def run_specific(job_id, callback=None):
    job = claim(job_id=job_id)
    if not job:
        return False
    try:
        if callback is None:
            execute(job)
        else:
            callback(job)
    except Exception as error:
        finish(job, error)
        raise
    finish(job)
    return True


def finish(job, error=None, now=None):
    now = int(time.time()) if now is None else int(now)
    if error is None:
        update = dict(state='done', completed=now, lease_until=0, last_error=None)
    else:
        # Store the type only: provider error text can include credentials/PII.
        update = dict(state='dead' if job['attempts'] >= MAX_ATTEMPTS else 'retry',
                      run_at=now+min(3600, 15*2**min(job['attempts']-1, 8)),
                      lease_until=0, last_error=type(error).__name__)
    return care.transact(lambda c: c.update('durable_jobs', update,
        {'id': job['id'], 'state': 'running', 'lease_token': job['lease_token']}).rowcount,
        guards=[])


def execute(job):
    import checkout
    import notifications
    if job['kind'] == 'create_email_link':
        import public_checkout
        public_checkout.create_link(job['payload'])
    elif job['kind'] == 'payment_event':
        checkout.process_event(job['payload'])
    elif job['kind'] == 'payment_reconcile':
        checkout.request(job['payload']['owner'],
                         dict(action='status', reference=job['payload']['reference']))
    elif job['kind'] == 'expire_hold':
        ref=job['payload']['reference']
        with care.connect(readonly=True) as c:
            row=c.select('desk_payments',['token','state','hold_until'],{'reference':ref}).fetchone()
        if row and row[1] in ('Pending','Payment failed') and row[2] and row[2]<=time.time():
            checkout.request(row[0],dict(action='status',reference=ref))
            checkout.expire_hold(ref)
    elif job['kind'] == 'notification':
        notifications.send_job(job)
    elif job['kind'] == 'reminders':
        import reminders
        care.transact(lambda c: reminders.sync(c, int(care.now().timestamp())),guards=[])
    else:
        raise ValueError('Unknown job kind')


def run_once(*, max_jobs=50):
    """Catch up from persistent records, then process due leased jobs."""
    import checkout
    import notifications
    now = int(time.time())
    def schedule(c):
        for ref, owner, hold, link, order in c.select('desk_payments',
                ['reference', 'token', 'hold_until', 'link_id', 'order_id'],
                {'state': {'$in': ['Pending', 'Payment failed']}}):
            if link or order:
                enqueue(c, 'payment_reconcile', f'{ref}:{now//60}',
                        dict(reference=ref, owner=owner))
            elif owner and str(owner).startswith('form-REQ-') and hold and int(hold) > now:
                # Auto-recover form submissions whose initial background link job was skipped or failed.
                enqueue(c, 'create_email_link', ref, dict(owner=owner, reference=ref))
            if hold:
                enqueue(c, 'expire_hold', f'{ref}:{hold}', dict(reference=ref), int(hold))
        notifications.enqueue_due(c)
        enqueue(c, 'reminders', str(now//60), {})
    care.transact(schedule, guards=[])
    processed = 0
    while processed < max_jobs:
        job = claim()
        if not job:
            break
        try:
            execute(job)
        except Exception as error:
            if job['kind'] in ('create_email_link','notification'):
                import logging
                logging.warning('Delivery failed job=%s attempt=%s cause=%s',job['kind'],job['attempts'],type(error).__name__)
            finish(job, error)
        else:
            finish(job)
        processed += 1
    return processed
