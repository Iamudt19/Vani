"""Run the durable CarePlus outbox, reconciliation and reminder worker.

The additive runtime schema upgrade runs before the worker. Initial data import
is still an explicit operator action. --once is suitable for a scheduler;
repeat invocations safely compete through DB leases.
"""
import argparse
import logging
import os
from pathlib import Path
import runpy
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'server'/'voice'))
from dotenv import load_dotenv
load_dotenv(ROOT/'.env')
import durable_jobs
import care
import storage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    care.db = Path(os.getenv('VANI_DB', str(care.db)))
    if storage.backend() == 'mongodb':
        db = storage.database()
        if not db['_vani_meta'].find_one({'_id': 'migration:careplus'}):
            raise RuntimeError('Complete the initial database import before starting the worker.')
        runpy.run_path(str(ROOT / 'scripts' / 'upgrade_runtime.py'), run_name='__main__')
    else:
        if not care.db.is_file():
            raise RuntimeError('Choose an initialized database with VANI_DB before starting the worker.')
        with care.connect(readonly=True) as c:
            if not c.has_table('durable_jobs'):
                raise RuntimeError('Run scripts/upgrade_runtime.py before starting the worker.')
    while True:
        try:
            durable_jobs.run_once()
        except Exception as error:
            logging.error('Worker cycle failed (%s)', type(error).__name__)
            if args.once:
                raise SystemExit(1) from None
        if args.once:
            return
        time.sleep(15)


if __name__ == '__main__':
    main()
