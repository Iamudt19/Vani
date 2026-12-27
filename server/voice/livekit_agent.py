"""LiveKit Cloud + Deepgram STT/TTS voice worker powered by Vani's backend.

Uses Deepgram for multilingual streaming speech recognition (nova-3, multi)
and voice synthesis (aura-asteria-en), Silero VAD for local turn detection, and
Vani's deterministic public_api.answer() engine for grounded hospital responses,
bookings, OTP verification, Email OTP lookup, and Razorpay payment links.

Install optional dependencies:
    pip install -r requirements-livekit.txt

Required environment variables:
    LIVEKIT_URL=wss://<your-project>.livekit.cloud
    LIVEKIT_API_KEY=<api-key>
    LIVEKIT_API_SECRET=<api-secret>
    DEEPGRAM_API_KEY=<deepgram-api-key>

Run locally (or deploy as a background worker):
    python server/voice/livekit_agent.py dev
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'server' / 'voice'))

from dotenv import load_dotenv
load_dotenv(ROOT / '.env')

logging.basicConfig(level=logging.INFO)
log = logging.getLogger('vani.livekit')


def _answer_sync(room_name: str, text: str, lang: str = 'en') -> dict:
    """Run Vani's booking & safety engine synchronously inside an executor."""
    import desk
    import public_api
    sid = f'lk-{room_name}'
    try:
        desk.call(sid, 'turn')
    except Exception:
        pass
    return public_api.answer(sid, text, '', lang)


async def _publish_transcript(room, role: str, text: str, extra: dict | None = None):
    payload = {'role': role, 'text': text, **(extra or {})}
    try:
        await room.local_participant.publish_data(
            json.dumps(payload).encode('utf-8'),
            reliable=True,
        )
    except Exception as exc:
        log.warning('Failed to publish transcript (%s)', type(exc).__name__)


async def entrypoint(ctx):
    from livekit import agents, rtc
    from livekit.agents import stt as stt_mod
    from livekit.plugins import deepgram, silero

    room = ctx.room
    sid = f'lk-{room.name}'

    import desk
    try:
        desk.call(sid, 'start')
    except Exception:
        pass

    await ctx.connect(auto_subscribe=agents.AutoSubscribe.AUDIO_ONLY)
    log.info('Joined LiveKit room=%s', room.name)

    vad = silero.VAD.load()
    dg_stt = deepgram.STT(
        # Legacy en-IN/nova-2 environment settings must not silently disable
        # the three-language microphone after a deployment.
        model=os.getenv('DEEPGRAM_MULTILINGUAL_STT_MODEL', 'nova-3'),
        language='multi',
        interim_results=True,
        smart_format=True,
    )
    dg_tts = deepgram.TTS(
        model=os.getenv('DEEPGRAM_TTS_MODEL', 'aura-asteria-en'),
    )

    audio_source = rtc.AudioSource(sample_rate=24000, num_channels=1)
    track = rtc.LocalAudioTrack.create_audio_track('vani-voice', audio_source)
    await room.local_participant.publish_track(track)

    speak_lock = asyncio.Lock()

    async def speak(text: str, extra: dict | None = None):
        if not text:
            return
        await _publish_transcript(room, 'assistant', text, extra)
        # Aura's configured English voice must not read Hindi or Kannada.
        # The web caller uses its matching browser voice for these languages.
        if extra and extra.get('browserSpeech'):
            return
        async with speak_lock:
            stream = dg_tts.synthesize(text)
            async for chunk in stream:
                await audio_source.capture_frame(chunk.frame)

    current_lang = 'en'

    async def handle_user_text(user_text: str):
        nonlocal current_lang
        clean = (user_text or '').strip()
        if not clean:
            return
        await _publish_transcript(room, 'user', clean)
        loop = asyncio.get_running_loop()
        try:
            result = await loop.run_in_executor(None, _answer_sync, room.name, clean, current_lang)
        except Exception as exc:
            log.warning('Vani answer failed (%s)', type(exc).__name__)
            result = {'reply': 'Sorry, I hit a temporary issue. Please try again.'}
        reply = (result or {}).get('reply') or 'Sorry, I did not catch that.'
        current_lang = result.get('detectedLang', current_lang)
        extra = {
            k: result[k]
            for k in ('step', 'booking', 'bookings', 'link', 'handoff', 'verified', 'afterHours')
            if k in (result or {})
        }
        extra.update(detectedLang=current_lang, browserSpeech=current_lang in ('hi', 'kn', 'hinglish'))
        await speak(reply, extra)

    # Allow typed turns / OTP keypad entries from /phone over DataChannel.
    @room.on('data_received')
    def on_data(packet: rtc.DataPacket):
        try:
            msg = json.loads(packet.data.decode('utf-8'))
            if msg.get('type') == 'text_turn' and msg.get('text'):
                asyncio.create_task(handle_user_text(str(msg['text'])))
        except Exception:
            pass

    @room.on('disconnected')
    def on_disconnect():
        try:
            desk.call(sid, 'end')
        except Exception:
            pass

    async def listen_to_track(remote_track: rtc.Track):
        if remote_track.kind != rtc.TrackKind.KIND_AUDIO:
            return
        audio_stream = rtc.AudioStream(remote_track)
        stt_stream = dg_stt.stream()

        async def push_audio():
            async for event in audio_stream:
                stt_stream.push_frame(event.frame)
            stt_stream.end_input()

        async def read_transcripts():
            async for ev in stt_stream:
                if ev.type == stt_mod.SpeechEventType.FINAL_TRANSCRIPT and ev.alternatives:
                    transcript = (ev.alternatives[0].text or '').strip()
                    if transcript:
                        await handle_user_text(transcript)

        await asyncio.gather(push_audio(), read_transcripts())

    @room.on('track_subscribed')
    def on_track(remote_track: rtc.Track, _pub, _participant):
        if remote_track.kind == rtc.TrackKind.KIND_AUDIO:
            asyncio.create_task(listen_to_track(remote_track))

    # Greet immediately once the caller joins
    greeting = 'Hello, this is CarePlus Hospital in Patna. How can I help you today?'
    await speak(greeting)

    # Keep worker alive while the room stays open
    while room.connection_state == rtc.ConnectionState.CONN_CONNECTED:
        await asyncio.sleep(1)
    try:
        desk.call(sid, 'end')
    except Exception:
        pass


def main():
    for var in ('LIVEKIT_URL', 'LIVEKIT_API_KEY', 'LIVEKIT_API_SECRET', 'DEEPGRAM_API_KEY'):
        if not os.getenv(var, '').strip():
            raise SystemExit(f'Missing required environment variable: {var}')
    try:
        from livekit import agents
    except ImportError:
        raise SystemExit(
            'Install LiveKit + Deepgram dependencies first:\n'
            '  pip install -r requirements-livekit.txt'
        )
    agents.cli.run_app(
        agents.WorkerOptions(
            entrypoint_fnc=entrypoint,
            num_idle_processes=0,
            load_threshold=1.0,
            port=0,
        )
    )


if __name__ == '__main__':
    main()
