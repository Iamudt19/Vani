"""Zero-dependency HS256 JWT access token generator for LiveKit Cloud."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time


def configured():
    return all(os.getenv(k, '').strip() for k in ('LIVEKIT_URL', 'LIVEKIT_API_KEY', 'LIVEKIT_API_SECRET'))


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def create_token(identity: str, room: str, *, ttl_seconds: int = 7200, name: str | None = None) -> dict:
    if not configured():
        raise RuntimeError('LiveKit Cloud is not configured.')
    api_key = os.environ['LIVEKIT_API_KEY'].strip()
    api_secret = os.environ['LIVEKIT_API_SECRET'].strip()
    ws_url = os.environ['LIVEKIT_URL'].strip()
    clean_room = re.sub(r'[^a-zA-Z0-9_-]', '', room)[:64] or ('vani-' + secrets.token_hex(4))
    clean_id = re.sub(r'[^a-zA-Z0-9_-]', '', identity)[:64] or ('caller-' + secrets.token_hex(4))
    now = int(time.time())
    header = {'alg': 'HS256', 'typ': 'JWT'}
    payload = {
        'iss': api_key,
        'sub': clean_id,
        'jti': secrets.token_hex(12),
        'nbf': now - 5,
        'exp': now + max(60, min(86400, int(ttl_seconds))),
        'name': name or clean_id,
        'video': {
            'roomJoin': True,
            'room': clean_room,
            'canPublish': True,
            'canSubscribe': True,
            'canPublishData': True,
        },
    }
    signing_input = f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}.{_b64url(json.dumps(payload, separators=(',', ':')).encode())}"
    sig = hmac.new(api_secret.encode('utf-8'), signing_input.encode('ascii'), hashlib.sha256).digest()
    return {
        'url': ws_url,
        'room': clean_room,
        'identity': clean_id,
        'token': f"{signing_input}.{_b64url(sig)}",
    }
