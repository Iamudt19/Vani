"""Start the local, loopback-only MongoDB replica set used by Vani."""
import shutil
import subprocess
import time
from pathlib import Path

from pymongo import MongoClient
from pymongo.errors import ConnectionFailure, OperationFailure

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / '.runtime' / 'mongodb'


def start():
    probe = MongoClient('mongodb://127.0.0.1:27017/?directConnection=true', serverSelectionTimeoutMS=1000)
    launched = False
    try:
        probe.admin.command('ping')
    except ConnectionFailure:
        candidates = list((ROOT / '.runtime').glob('mongodb-*/bin/mongod'))
        binary = shutil.which('mongod') or (str(candidates[0]) if candidates else None)
        if not binary:
            raise SystemExit('mongod is missing. Install MongoDB Community or extract its macOS tarball into .runtime/. See README.')
        RUNTIME.mkdir(parents=True, exist_ok=True)
        data = RUNTIME / 'data'
        data.mkdir(exist_ok=True)
        with (RUNTIME / 'startup.log').open('ab') as log:
            subprocess.Popen([binary, '--dbpath', str(data), '--bind_ip', '127.0.0.1', '--nounixsocket',
                              '--port', '27017', '--replSet', 'vani', '--logpath', str(RUNTIME / 'mongod.log'), '--logappend'],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        launched = True
    try:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            try:
                hello = probe.admin.command('hello')
                if hello.get('setName') == 'vani' and hello.get('isWritablePrimary'):
                    print('MongoDB ready: 127.0.0.1:27017 (replica set vani)')
                    return
                if hello.get('setName') and hello['setName'] != 'vani':
                    raise SystemExit('Port 27017 belongs to another replica set. Configure MONGODB_URI for that server.')
                if launched and not hello.get('setName'):
                    try:
                        probe.admin.command('replSetInitiate', {'_id': 'vani', 'members': [{'_id': 0, 'host': '127.0.0.1:27017'}]})
                    except OperationFailure as exc:
                        if exc.code not in (23, 93):
                            raise
                elif not launched and not hello.get('setName'):
                    raise SystemExit('An existing standalone MongoDB owns port 27017. Vani requires a replica set; use Atlas or configure a dedicated local replica set.')
            except ConnectionFailure:
                pass
            time.sleep(.5)
        raise SystemExit('MongoDB did not become ready. Check .runtime/mongodb/mongod.log.')
    finally:
        probe.close()


if __name__ == '__main__':
    start()
