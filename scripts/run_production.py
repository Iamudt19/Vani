"""Prepare an initialized database and launch the public service.

Only the additive runtime schema upgrade runs automatically. The initial data
import remains an explicit operator action and must never run during startup.
"""
import os
import runpy
import sys
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    # Fail closed rather than silently using a local SQLite database on Render.
    # Render supplies these variables through its service Environment settings.
    if os.environ.get('VANI_STORAGE', '').lower() != 'mongodb':
        sys.exit('Set VANI_STORAGE=mongodb for the production service.')
    if not os.environ.get('MONGODB_URI', '').strip():
        sys.exit('Set MONGODB_URI in the service environment.')
    if not os.environ.get('PORT', '').strip():
        sys.exit('Set PORT to run the public service (Render supplies it).')

    os.environ['VANI_SKIP_STARTUP_SETUP'] = '1'
    os.chdir(root)
    # Render's free plan does not provide an interactive Shell. The upgrade is
    # idempotent, requires the initial migration marker, and only adds runtime
    # collections/indexes; it never seeds or replaces hospital records.
    runpy.run_path(str(root / 'scripts' / 'upgrade_runtime.py'), run_name='__main__')
    os.execv(sys.executable, [sys.executable, str(root / 'scripts/serve.py')])


if __name__ == '__main__':
    main()
