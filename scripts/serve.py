"""Deployment entry point: validate existing storage and serve, never seed/migrate."""
import os
from pathlib import Path
import runpy
import sys
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]


def main():
    load_dotenv(ROOT / '.env')
    sys.path.insert(0, str(ROOT / 'server/voice'))
    sys.path.insert(0, str(ROOT))
    import public_api
    public_api.validate_config()
    if os.getenv('VANI_STORAGE') == 'mongodb':
        if not os.getenv('MONGODB_URI') or not os.getenv('MONGODB_DATABASE'):
            raise ValueError('MongoDB deployment requires MONGODB_URI and MONGODB_DATABASE')
    elif os.getenv('VANI_DEMO_MODE') != 'true':
        raise ValueError('Public deployment requires MongoDB, or explicit fictional SQLite demo mode')
    os.environ.setdefault('PORT', '10000')
    os.chdir(ROOT)
    runpy.run_path(str(ROOT / 'server/voice/careplus_app.py'), run_name='__main__')


if __name__ == '__main__':
    main()
