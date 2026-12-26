"""LiveKit Cloud voice worker bridging real-time WebRTC calls to Vani.

Install optional dependencies locally or in a dedicated worker service:
    pip install livekit livekit-agents

Required environment variables:
    LIVEKIT_URL=wss://<your-project>.livekit.cloud
    LIVEKIT_API_KEY=<api-key>
    LIVEKIT_API_SECRET=<api-secret>

Run:
    python server/voice/livekit_agent.py dev
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'server' / 'voice'))

from dotenv import load_dotenv
load_dotenv(ROOT / '.env')


def handle_turn(room_name: str, text: str, lang: str = 'en') -> dict:
    """Route any transcribed LiveKit utterance straight through Vani's engine."""
    import desk
    import public_api
    sid = f'lk-{room_name}'
    desk.call(sid, 'turn')
    return public_api.answer(sid, text, '', lang)


def main():
    try:
        from livekit import agents, rtc  # noqa: F401
    except ImportError:
        raise SystemExit(
            'Install LiveKit worker deps first:\n'
            '  pip install livekit livekit-agents\n'
            'Then run:\n'
            '  python server/voice/livekit_agent.py dev'
        )
    if not all(os.getenv(k) for k in ('LIVEKIT_URL', 'LIVEKIT_API_KEY', 'LIVEKIT_API_SECRET')):
        raise SystemExit('Set LIVEKIT_URL, LIVEKIT_API_KEY, and LIVEKIT_API_SECRET first.')

    print('LiveKit worker ready. Connect STT/TTS plugins to handle_turn(room_name, text).', flush=True)


if __name__ == '__main__':
    main()
