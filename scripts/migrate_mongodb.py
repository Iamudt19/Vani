"""Copy a consistent CarePlus SQLite snapshot into empty MongoDB collections.

The source file is never modified. Re-running after a successful migration
does not overwrite MongoDB changes. Stop Vani before the initial cutover.
"""
import argparse
import datetime as dt
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server' / 'voice'))
import storage


def migrate(source, db=None):
    target = db if db is not None else storage.database()
    storage.ensure_mongo_schema(target)
    marker = target['_vani_meta'].find_one({'_id': 'migration:careplus'})
    if marker:
        return {'already_migrated': True, 'counts': marker['counts']}
    if any(target[name].find_one() for name in storage.SCHEMA):
        raise ValueError('Target collections contain data without a migration marker. Choose an empty MONGODB_DATABASE; existing documents will not be overwritten.')
    source = Path(source).resolve()
    # Apply any missing legacy schema upgrades to the snapshot, never the source.
    with tempfile.TemporaryDirectory(prefix='vani-migration-') as tmp:
        snapshot = Path(tmp) / 'careplus.sqlite'
        if source.exists():
            with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as original, sqlite3.connect(snapshot) as copy:
                original.backup(copy)
        import care, booking, desk
        old_path, old_backend = care.db, os.environ.get('VANI_STORAGE')
        try:
            os.environ['VANI_STORAGE'] = 'sqlite'
            care.db = snapshot
            care.setup(); booking.setup(); desk.setup()
        finally:
            care.db = old_path
            if old_backend is None:
                os.environ.pop('VANI_STORAGE', None)
            else:
                os.environ['VANI_STORAGE'] = old_backend
        counts = {}
        with sqlite3.connect(snapshot) as sql, storage.MongoStore(target) as store:
            if sql.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('Source contains invalid references; migration aborted.')
            # Recheck under the transaction guard to prevent two simultaneous imports.
            marker = target['_vani_meta'].find_one({'_id': 'migration:careplus'}, session=store.session)
            if marker:
                return {'already_migrated': True, 'counts': marker['counts']}
            for table, columns in storage.SCHEMA.items():
                rows = sql.execute(f'SELECT rowid,{",".join(columns)} FROM {table} ORDER BY rowid').fetchall()
                docs = [storage.document_values(table,dict(zip(['_order', *columns], row))) for row in rows]
                if docs:
                    target[table].insert_many(docs, session=store.session)
                highest = max([0, *[row[0] for row in rows]])
                if table in ('desk_events', 'desk_handoffs'):
                    highest = max(highest, max([0, *[row[1] for row in rows]]))
                target['_vani_meta'].update_one({'_id': 'sequence:' + table}, {'$set': {'value': highest}}, upsert=True, session=store.session)
                counts[table] = len(docs)
            target['_vani_meta'].insert_one({'_id': 'migration:careplus', 'counts': counts,
                'at': dt.datetime.now(dt.timezone.utc), 'source': source.name}, session=store.session)
        return {'already_migrated': False, 'counts': counts}


if __name__ == '__main__':
    load_dotenv(ROOT / '.env')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT / 'server/voice/careplus.sqlite')
    args = parser.parse_args()
    result = migrate(args.source)
    print('Already migrated; MongoDB data preserved.' if result['already_migrated'] else 'Migration committed; original SQLite file preserved.')
    for name, count in result['counts'].items():
        print(f'  {name}: {count}')
