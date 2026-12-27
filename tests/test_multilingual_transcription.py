"""Provider contract, language preservation and bounded microphone requests."""
import asyncio
import base64
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server' / 'voice'))
sys.path.insert(0, str(ROOT))
import transcription


class TranscriptionTest(unittest.TestCase):
    def setUp(self):
        key = patch.dict(os.environ, {'DEEPGRAM_API_KEY': 'fixture-not-a-real-key'})
        key.start()
        self.addCleanup(key.stop)

    def test_native_script_transcripts_are_preserved_even_at_low_confidence(self):
        for text, lang in [('मुझे डॉक्टर से मिलना है', 'hi'), ('ನನಗೆ ವೈದ್ಯರನ್ನು ಭೇಟಿಯಾಗಬೇಕು', 'kn'), ('I need an appointment', 'en')]:
            reply = Mock()
            reply.json.return_value = {'results': {'channels': [{'alternatives': [{
                'transcript': text, 'languages': [lang], 'confidence': .12,
            }]}]}}
            with self.subTest(lang=lang), patch.object(transcription.requests, 'post', return_value=reply) as post:
                result = transcription.transcribe(base64.b64encode(b'fixture-audio').decode(), 'audio/webm;codecs=opus')
                self.assertEqual(result, {'transcript': text, 'detectedLang': lang})
                params = post.call_args.kwargs['params']
                self.assertIn(('model', 'nova-3'), params)
                self.assertIn(('language', 'multi'), params)
                self.assertEqual({v for k,v in params if k == 'language_hint'}, {'en','hi','kn'})
                self.assertEqual(post.call_args.kwargs['data'], b'fixture-audio')

    def test_invalid_audio_never_calls_the_provider(self):
        for audio, mime in [('', 'audio/webm'), ('invalid!', 'audio/webm'), ('YWJj', 'text/plain'), (123, 'audio/webm'), ('YQ==', None), ('A' * 2000004, 'audio/webm')]:
            with self.subTest(mime=mime), patch.object(transcription.requests, 'post') as post:
                with self.assertRaises(ValueError):
                    transcription.transcribe(audio, mime)
                post.assert_not_called()

    def test_missing_provider_key_has_actionable_error_and_no_request(self):
        with patch.dict(os.environ, {'DEEPGRAM_API_KEY': ''}), patch.object(transcription.requests, 'post') as post:
            self.assertFalse(transcription.configured())
            with self.assertRaises(transcription.TranscriptionUnavailable):
                transcription.transcribe('YQ==', 'audio/mp4')
            post.assert_not_called()

    def test_provider_errors_do_not_expose_credentials_or_audio(self):
        error = transcription.requests.RequestException('fixture-not-a-real-key private audio')
        with patch.object(transcription.requests, 'post', side_effect=error):
            with self.assertRaises(transcription.TranscriptionUnavailable) as caught:
                transcription.transcribe('YQ==', 'audio/ogg')
        self.assertNotIn('fixture-not-a-real-key', str(caught.exception))
        self.assertNotIn('private audio', str(caught.exception))

    def test_silence_returns_no_invented_transcript(self):
        reply=Mock()
        reply.json.return_value={'results': {'channels': [{'alternatives': [{'transcript': ''}]}]}}
        with patch.object(transcription.requests, 'post', return_value=reply):
            self.assertEqual(transcription.transcribe('YQ==','audio/wav')['transcript'],'')

    def test_streaming_accumulates_final_segments_and_handles_empty_endpoint(self):
        from server.voice.providers.live_providers import DeepgramSTTProvider

        class Socket:
            def __aiter__(self):
                async def messages():
                    for text, final, endpoint in [('मुझे डॉक्टर', True, False), ('से मिलना है', True, False), ('', True, True)]:
                        yield json.dumps({'type':'Results','is_final':final,'speech_final':endpoint,
                                          'channel':{'alternatives':[{'transcript':text,'languages':['hi']}]}})
                return messages()

        async def run():
            provider=DeepgramSTTProvider('fixture')
            provider._ws=Socket()
            await provider._reader_loop()
            events=[event async for event in provider.receive_events()]
            finals=[event for event in events if event.kind=='final']
            self.assertEqual(len(finals),1)
            self.assertEqual(finals[0].text,'मुझे डॉक्टर से मिलना है')
            self.assertEqual(finals[0].lang,'hi')
        asyncio.run(run())


if __name__=='__main__':
    unittest.main()
