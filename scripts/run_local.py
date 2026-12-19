"""Launch Vani and its configured local MongoDB service."""
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env')
sys.path.insert(0, str(ROOT / 'server' / 'voice'))
import storage

if storage.backend() == 'mongodb':
    uri = os.getenv('MONGODB_URI', 'mongodb://127.0.0.1:27017/?replicaSet=vani')
    if uri.startswith('mongodb://') and urlsplit(uri).hostname in ('127.0.0.1', 'localhost') and (urlsplit(uri).port or 27017) == 27017:
        from start_mongodb import start
        start()
    from migrate_mongodb import migrate
    result = migrate(Path(os.getenv('VANI_DB', ROOT / 'server/voice/careplus.sqlite')))
    print('MongoDB storage ready.', flush=True)
os.chdir(ROOT)
os.execv(sys.executable, [sys.executable, str(ROOT / 'server/voice/app.py')])
