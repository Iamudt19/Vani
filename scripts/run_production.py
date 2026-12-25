"""Launch the public service without seeding, migrating, or initializing MongoDB.

The database must already be compatible with the running application. Database
preparation is an explicit operator action, never part of a web process start.
"""
import os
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
    os.execv(sys.executable, [sys.executable, str(root / 'server/voice/app.py')])


if __name__ == '__main__':
    main()
