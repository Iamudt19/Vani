"""Bounded, in-memory microphone transcription using the existing Deepgram key."""
import base64
import binascii
import os

import requests

MAX_AUDIO = 1500000
MIME_TYPES = {'audio/webm', 'audio/ogg', 'audio/mp4', 'audio/wav'}


class TranscriptionUnavailable(Exception):
    pass


def configured():
    return bool(os.getenv('DEEPGRAM_API_KEY', '').strip())


def transcribe(encoded, mime):
    if not isinstance(encoded, str) or not encoded or len(encoded) > 4 * ((MAX_AUDIO + 2) // 3):
        raise ValueError('Microphone recording is empty or too large.')
    if not isinstance(mime, str) or mime.split(';', 1)[0] not in MIME_TYPES:
        raise ValueError('Unsupported microphone audio format.')
    try:
        audio = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError('Invalid microphone recording.') from None
    if not audio or len(audio) > MAX_AUDIO:
        raise ValueError('Microphone recording is empty or too large.')
    key = os.getenv('DEEPGRAM_API_KEY', '').strip()
    if not key:
        raise TranscriptionUnavailable('Multilingual transcription is unavailable. Choose your language for browser recognition or type your message.')
    try:
        response = requests.post(
            'https://api.deepgram.com/v1/listen',
            params=[('model', 'nova-3'), ('language', 'multi'),
                    ('language_hint', 'en'), ('language_hint', 'hi'), ('language_hint', 'kn'),
                    ('smart_format', 'true'), ('mip_opt_out', 'true')],
            headers={'Authorization': 'Token ' + key, 'Content-Type': mime.split(';', 1)[0]},
            data=audio, timeout=(4, 16),
        )
        response.raise_for_status()
        payload = response.json()
        channel = payload['results']['channels'][0]
        alternative = channel['alternatives'][0]
        text = alternative.get('transcript', '')
        if not isinstance(text, str):
            raise ValueError('Invalid transcript')
        languages = alternative.get('languages') or [channel.get('detected_language', '')]
        detected = next((code for code in languages if code in ('en', 'hi', 'kn')), '')
        # A successful transcript is never discarded just for a low confidence
        # score, which is particularly common for short Hindi/Kannada answers.
        return {'transcript': text.strip(), 'detectedLang': detected}
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
        raise TranscriptionUnavailable('Speech transcription is temporarily unavailable. Please retry or type your message.') from None
