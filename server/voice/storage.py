"""Document CRUD shared by the CarePlus MongoDB and offline SQLite backends.

MongoDB is the persistent store in Mongo mode; no SQLite mirror is used.
Transactions acquire a shared guard before reading availability so competing
callers cannot confirm overlapping reservations (including across processes).
"""
import os
import atexit
import json
import sqlite3
import time
from functools import lru_cache

SCHEMA = {
    'hospital': 'detail value',
    'doctors': 'id name specialty weekdays start end fee',
    'nurses': 'id name department shift hours',
    'beds': 'id type room daily status',
    'patients': 'id name age bed doctor',
    'departments': 'name hours',
    'services': 'name rupees',
    'appointments': 'id patient doctor date time status',
    'bookings': 'id bed arrival departure patient age mobile days total status expires session',
    'booking_calls': 'session state expires',
    'ambulances': 'id driver kind rate',
    'trips': 'id vehicle patient mobile pickup destination start finish fee status',
    'appointment_contacts': 'id mobile fee',
    'waitlist': 'id service resource patient mobile earliest latest status created booking',
    'waitlist_slots': 'id service resource start source',
    'waitlist_alerts': 'id entry slot expires status created booking',
    'labs': 'id test department patient mobile start fee status',
    'sms_calls': 'session enabled verified expires',
    'sms_bookings': 'reference',
    'sms_limits': 'recipient at',
    'reminder_inboxes': 'id mailbox reference',
    'appointment_reminders': 'id reference start lead created response responded',
    'desk_calls': 'token started seen ended',
    'desk_events': 'id token at language service stage source reference latency',
    'desk_handoffs': 'id token at department reason priority owner status summary transfer',
    'desk_payments': 'reference token amount state order_id link_id link_url payment_id paid_at sms_id link_ref sent_at preference notify_email receipt survey_opt_in feedback',
}
SCHEMA = {name: fields.split() for name, fields in SCHEMA.items()}
PRIMARY = {name: fields[0] for name, fields in SCHEMA.items() if name != 'sms_limits'}
REFERENCES = {
    'patients': {'bed': ('beds', 'id'), 'doctor': ('doctors', 'id')},
    'appointments': {'doctor': ('doctors', 'id')},
    'bookings': {'bed': ('beds', 'id')},
    'trips': {'vehicle': ('ambulances', 'id')},
    'appointment_contacts': {'id': ('appointments', 'id')},
    'waitlist_alerts': {'entry': ('waitlist', 'id'), 'slot': ('waitlist_slots', 'id')},
    'labs': {'test': ('services', 'name'), 'department': ('departments', 'name')},
}


def backend():
    value = os.getenv('VANI_STORAGE', 'sqlite').lower()
    if value not in ('sqlite', 'mongodb'):
        raise ValueError('VANI_STORAGE must be sqlite or mongodb')
    return value


@lru_cache(maxsize=None)
def mongo_client(uri):
    from pymongo import MongoClient
    client = MongoClient(uri, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000,
                         appname='Vani', tz_aware=True)
    try:
        client.admin.command('ping')
        hello = client.admin.command('hello')
    except Exception:
        client.close()
        raise
    if not (hello.get('setName') or hello.get('msg') == 'isdbgrid'):
        client.close()
        raise RuntimeError('Vani needs a MongoDB replica set for atomic bookings. Run scripts/start_mongodb.py or use Atlas.')
    atexit.register(client.close)
    return client


def mongo_database(uri, name):
    return mongo_client(uri)[name]


def document_values(table, values):
    values = dict(values)
    if table == 'booking_calls' and isinstance(values.get('state'), str):
        values['state'] = json.loads(values['state'])
    return values


def database():
    return mongo_database(os.getenv('MONGODB_URI', 'mongodb://127.0.0.1:27017/?replicaSet=vani'),
                          os.getenv('MONGODB_DATABASE', 'vani'))


def ensure_mongo_schema(db):
    existing = set(db.list_collection_names())
    for table in SCHEMA:
        if table not in existing:
            db.create_collection(table)
        if table in PRIMARY:
            db[table].create_index(PRIMARY[table], unique=True)
        db[table].create_index('_order')
    db.patients.create_index('bed', unique=True, partialFilterExpression={'bed': {'$type': 'string'}})
    db.appointments.create_index([('doctor', 1), ('date', 1), ('time', 1)], unique=True,
                                 partialFilterExpression={'status': 'Confirmed'})
    db.labs.create_index([('department', 1), ('start', 1)], unique=True,
                         partialFilterExpression={'status': 'Confirmed'})
    db.desk_payments.create_index('payment_id', unique=True,
                                  partialFilterExpression={'payment_id': {'$type': 'string'}})
    db.bookings.create_index([('bed', 1), ('status', 1), ('arrival', 1), ('departure', 1)])
    db.trips.create_index([('vehicle', 1), ('status', 1), ('start', 1), ('finish', 1)])
    db.booking_calls.create_index('expires')
    db.waitlist.create_index([('status', 1), ('created', 1)])
    db.waitlist_alerts.create_index([('status', 1), ('expires', 1)])
    db.desk_payments.create_index([('token', 1), ('_order', -1)])
    db.sms_limits.create_index([('recipient', 1), ('at', 1)])
    db.reminder_inboxes.create_index('mailbox')
    db.appointment_reminders.create_index([('reference', 1), ('start', 1)])
    db['_vani_meta'].update_one({'_id': 'transaction_guard'}, {'$setOnInsert': {'version': 0}}, upsert=True)


class Result:
    def __init__(self, rows=(), columns=(), rowcount=0, lastrowid=None):
        self.rows = iter(rows)
        self.description = [(name,) for name in columns]
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def __iter__(self):
        return self.rows

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)


def sql_filter(where):
    parts, values = [], []
    for key, value in (where or {}).items():
        if key in ('$or', '$and'):
            children = [sql_filter(child) for child in value]
            parts.append('(' + (' OR ' if key == '$or' else ' AND ').join(x[0] for x in children) + ')')
            values.extend(v for _, args in children for v in args)
            continue
        if not isinstance(value, dict):
            value = {'$eq': value}
        if key not in {col for fields in SCHEMA.values() for col in fields}:
            raise ValueError('Unknown field')
        for op, operand in value.items():
            if op in ('$in', '$nin'):
                if not operand:
                    parts.append('0' if op == '$in' else '1')
                else:
                    parts.append(f'"{key}" {"NOT IN" if op == "$nin" else "IN"} ({",".join("?" for _ in operand)})')
                    values.extend(operand)
            elif operand is None and op in ('$eq', '$ne'):
                parts.append(f'"{key}" IS {"NOT " if op == "$ne" else ""}NULL')
            else:
                operator = {'$eq': '=', '$ne': '!=', '$lt': '<', '$lte': '<=', '$gt': '>', '$gte': '>='}[op]
                parts.append(f'"{key}" {operator} ?')
                values.append(operand)
    return ' AND '.join(parts) or '1', values


class SQLiteStore:
    is_mongo = False

    def __init__(self, path):
        self.conn = sqlite3.connect(path, timeout=15)
        self.conn.execute('PRAGMA foreign_keys=ON')

    def __enter__(self):
        return self

    def __exit__(self, typ, value, traceback):
        try:
            self.conn.__exit__(typ, value, traceback)
        finally:
            self.conn.close()

    def execute(self, *args):
        return self.conn.execute(*args)

    def executescript(self, sql):
        return self.conn.executescript(sql)

    def has_table(self, table):
        return bool(self.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())

    def select(self, table, columns=None, where=None, order=(), limit=None):
        fields = SCHEMA[table] if columns is None else columns
        clause, values = sql_filter(where)
        ordering = ','.join(f'{"rowid" if key == "_order" else key} {"DESC" if direction < 0 else "ASC"}' for key, direction in order)
        sql = f'SELECT {",".join(fields)} FROM {table} WHERE {clause}'
        if ordering:
            sql += ' ORDER BY ' + ordering
        if limit is not None:
            sql += ' LIMIT ' + str(int(limit))
        return self.execute(sql, values)

    def insert(self, table, values, ignore=False, replace=False):
        prefix = 'INSERT OR IGNORE' if ignore else 'INSERT OR REPLACE' if replace else 'INSERT'
        return self.execute(f'{prefix} INTO {table} ({",".join(values)}) VALUES ({",".join("?" for _ in values)})', list(values.values()))

    def update(self, table, values, where):
        clause, args = sql_filter(where)
        return self.execute(f'UPDATE {table} SET {",".join(key+"=?" for key in values)} WHERE {clause}', [*values.values(), *args])

    def delete(self, table, where):
        clause, args = sql_filter(where)
        return self.execute(f'DELETE FROM {table} WHERE {clause}', args)

    def upsert(self, table, key, values, defaults=None):
        clause, args = sql_filter(key)
        if self.execute(f'SELECT 1 FROM {table} WHERE {clause}', args).fetchone():
            return self.update(table, values, key)
        return self.insert(table, {**(defaults or {}), **key, **values})


class MongoStore:
    is_mongo = True

    def __init__(self, db=None):
        self.db = db if db is not None else database()
        self.session = None

    def __enter__(self):
        from pymongo.errors import OperationFailure
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern
        self.session = self.db.client.start_session()
        deadline = time.monotonic() + 15
        while True:
            self.session.start_transaction(read_concern=ReadConcern('snapshot'), write_concern=WriteConcern('majority'))
            try:
                guard = self.db['_vani_meta'].update_one({'_id': 'transaction_guard'}, {'$inc': {'version': 1}}, session=self.session)
                if not guard.matched_count:
                    raise RuntimeError('Booking transaction guard missing from the configured database.')
                return self
            except OperationFailure as exc:
                if self.session.in_transaction:
                    self.session.abort_transaction()
                if not exc.has_error_label('TransientTransactionError') or time.monotonic() >= deadline:
                    self.session.end_session()
                    raise
                time.sleep(.02)
            except BaseException:
                self.session.end_session()
                raise

    def __exit__(self, typ, value, traceback):
        from pymongo.errors import PyMongoError
        try:
            if typ:
                if self.session.in_transaction:
                    self.session.abort_transaction()
            else:
                deadline = time.monotonic() + 15
                while True:
                    try:
                        self.session.commit_transaction()
                        break
                    except PyMongoError as exc:
                        if not exc.has_error_label('UnknownTransactionCommitResult') or time.monotonic() >= deadline:
                            raise
        finally:
            self.session.end_session()

    def execute(self, sql, args=()):
        if sql.strip().upper() == 'BEGIN IMMEDIATE':
            return Result()
        raise RuntimeError('SQL is unavailable in MongoDB mode; use document CRUD')

    def has_table(self, table):
        return table in SCHEMA

    def select(self, table, columns=None, where=None, order=(), limit=None):
        fields = SCHEMA[table] if columns is None else columns
        collection = self.db[table]
        if fields == ['count(*)']:
            return Result([(collection.count_documents(where or {}, session=self.session),)], fields)
        projection = {field: 1 for field in fields if field != '1'}
        projection['_id'] = 0 if projection else 1
        cursor = collection.find(where or {}, projection, session=self.session).sort(list(order) or [('_order', 1)])
        if limit is not None:
            cursor = cursor.limit(limit)
        rows = []
        for row in cursor:
            if table == 'booking_calls' and isinstance(row.get('state'), dict):
                row['state'] = json.dumps(row['state'])
            rows.append(tuple(1 if field == '1' else row.get(field) for field in fields))
        return Result(rows, fields)

    def validate(self, table, values):
        for field, (target, key) in REFERENCES.get(table, {}).items():
            if values.get(field) is not None and not self.select(target, ['1'], {key: values[field]}, limit=1).fetchone():
                raise ValueError(f'Unknown {target} reference')

    def insert(self, table, values, ignore=False, replace=False):
        from pymongo import ReturnDocument
        values = document_values(table, values)
        primary = PRIMARY.get(table)
        existing = self.db[table].find_one({primary: values[primary]}, session=self.session) if primary and values.get(primary) is not None else None
        if existing and ignore:
            return Result()
        if existing and not replace:
            raise ValueError(f'Duplicate {table} record')
        self.validate(table, values)
        counter = self.db['_vani_meta'].find_one_and_update({'_id': 'sequence:' + table}, {'$inc': {'value': 1}},
                    upsert=True, return_document=ReturnDocument.AFTER, session=self.session)['value']
        if table in ('desk_events', 'desk_handoffs') and values.get('id') is None:
            values['id'] = counter
        doc = {key: values.get(key) for key in SCHEMA[table]}
        doc['_order'] = existing['_order'] if existing else counter
        if existing:
            self.db[table].replace_one({'_id': existing['_id']}, doc, session=self.session)
        else:
            self.db[table].insert_one(doc, session=self.session)
        return Result(rowcount=1, lastrowid=values.get('id', counter))

    def update(self, table, values, where):
        values = document_values(table, values)
        self.validate(table, values)
        result = self.db[table].update_many(where, {'$set': values}, session=self.session)
        return Result(rowcount=result.matched_count)

    def delete(self, table, where):
        return Result(rowcount=self.db[table].delete_many(where, session=self.session).deleted_count)

    def upsert(self, table, key, values, defaults=None):
        if self.select(table, ['1'], key, limit=1).fetchone():
            return self.update(table, values, key)
        return self.insert(table, {**(defaults or {}), **key, **values})


def connect(path):
    return MongoStore() if backend() == 'mongodb' else SQLiteStore(path)
