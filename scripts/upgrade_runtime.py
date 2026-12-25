"""Explicit additive runtime schema upgrade; no seeding and no record replacement."""
from pathlib import Path
import os
import sys
from dotenv import load_dotenv

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'server/voice'))


def main():
    load_dotenv(ROOT/'.env')
    import storage,care,booking,desk
    if storage.backend()=='mongodb':
        db=storage.database()
        if not db['_vani_meta'].find_one({'_id':'migration:careplus'}):
            raise RuntimeError('Initial import must be completed separately before upgrading runtime indexes')
        storage.ensure_mongo_schema(db)
    else:
        care.db=Path(os.getenv('VANI_DB',str(care.db)))
        if not care.db.is_file():
            raise RuntimeError('Choose an existing SQLite database; this command does not seed one')
        booking.setup();desk.setup()
    print('Additive runtime schema upgrade complete; existing records preserved.')


if __name__=='__main__':main()
