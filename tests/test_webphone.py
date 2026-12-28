"""Caller-only HTTP contract, line ownership and hangup ordering."""
import base64
from http.client import HTTPConnection
import io
from pathlib import Path
import sys
import threading
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.telephony.webphone import MAX_AUDIO, PhoneError, WebPhone, make_server
from server.telephony.bridge import CarePlusClient


class API:
    language = "en"

    def request(self, path):
        return dict(channel="sip-demo")

    def __init__(self):
        self.events = []

    def start(self, session):
        self.events.append("start")

    def end(self, session):
        self.events.append("end")

    def ask(self, session, text):
        self.events.append("ask")
        return dict(reply="Hospital reception is open all day.")

    def speech(self, text):
        return bytes(1600)

    def speech_wav(self, text):
        output = io.BytesIO()
        with wave.open(output, 'wb') as audio:
            audio.setparams((1, 2, 24000, 0, 'NONE', ''))
            audio.writeframes(self.speech(text))
        return output.getvalue()


class Recognizer:
    def transcribe(self, pcm):
        return "When is reception open?"


class VoiceQualityTests(unittest.TestCase):
    def wav(self, rate=24000):
        output = io.BytesIO()
        with wave.open(output, 'wb') as audio:
            audio.setparams((1, 2, rate, 0, 'NONE', ''))
            audio.writeframes(bytes(2400))
        return output.getvalue()

    def test_web_voice_keeps_native_samples_and_uses_normal_pace(self):
        api = CarePlusClient('http://localhost', 'en')
        calls = []
        original = self.wav()
        def request(path, body):
            calls.append((path, body))
            return original
        api.request = request
        result = api.speech_wav('Welcome to CarePlus.')
        with wave.open(io.BytesIO(result)) as audio:
            self.assertEqual(audio.getframerate(), 24000)
            self.assertEqual(audio.readframes(1200), bytes(2400))
        self.assertEqual(calls[0][1]['speed'], 1)
        self.assertEqual(calls[0][1]['voice'], 'af_heart')

    def test_long_reply_has_bounded_chunks_and_short_pause(self):
        api = CarePlusClient('http://localhost', 'en')
        calls = []
        def request(path, body):
            calls.append(body['text'])
            return self.wav()
        api.request = request
        result = api.speech_wav('Hospital information. ' * 40)
        self.assertGreater(len(calls), 1)
        self.assertTrue(all(len(part) <= 550 for part in calls))
        with wave.open(io.BytesIO(result)) as audio:
            self.assertEqual(audio.getnframes(), len(calls)*1200+(len(calls)-1)*2400)
        with self.assertRaises(ValueError):
            api.speech_wav('  ')

    def test_voice_format_cannot_change_between_phrases(self):
        api = CarePlusClient('http://localhost', 'en')
        replies = iter([self.wav(), self.wav(16000)])
        api.request = lambda *_: next(replies)
        with self.assertRaises(ValueError):
            api.speech_wav('Hospital information. ' * 40)


class PhoneTests(unittest.TestCase):
    def setUp(self):
        self.api = API()
        self.line = threading.Lock()
        self.phone = WebPhone(self.api, Recognizer(), self.line)

    def test_only_extension_100_and_one_shared_line(self):
        with self.assertRaises(PhoneError):
            self.phone.start("911")
        self.line.acquire()  # An Asterisk call owns the same line.
        with self.assertRaises(PhoneError) as caught:
            self.phone.start("100")
        self.assertEqual(caught.exception.status, 409)
        self.line.release()
        call = self.phone.start("100")
        with self.assertRaises(PhoneError):
            self.phone.start("100")
        self.phone.end(call["call"])
        self.assertFalse(self.line.locked())

    def test_audio_turn_uses_recognizer_and_returns_playable_mono_wav(self):
        call = self.phone.start("100")
        result = self.phone.turn(call["call"], pcm=bytes(16000), utterance=1)
        self.assertIn("open all day", result["reply"])
        self.assertEqual(set(result["timingMs"]), {"queue", "recognition", "answer", "voice"})
        self.assertEqual(result["timingMs"], self.phone.snapshot()["timingMs"])
        self.assertFalse(result["extendedPause"])
        with wave.open(io.BytesIO(base64.b64decode(result["audio"]))) as audio:
            self.assertEqual((audio.getnchannels(), audio.getsampwidth(), audio.getframerate()), (1, 2, 24000))
        self.assertEqual(self.api.events, ["start", "ask"])
        self.phone.end(call["call"])

    def test_unauthorized_tokens_and_audio_limits(self):
        call = self.phone.start("100")
        for pcm in (b"", bytes(321), bytes(MAX_AUDIO + 2)):
            with self.assertRaises(PhoneError):
                self.phone.turn(call["call"], pcm=pcm, utterance=1)
        for text in (None, "", "x" * 401, 12):
            with self.assertRaises(PhoneError):
                self.phone.turn(call["call"], text=text)
        with self.assertRaises(PhoneError) as caught:
            self.phone.turn("another-caller", text="hello")
        self.assertEqual(caught.exception.status, 410)
        self.phone.end(call["call"])

    def test_repeat_does_not_repeat_booking_and_goodbye_releases_line(self):
        call = self.phone.start("100")
        repeated = self.phone.turn(call["call"], text="repeat that")
        self.assertEqual(repeated["reply"], call["reply"])
        result = self.phone.turn(call["call"], text="end call")
        self.assertTrue(result["ended"])
        self.assertEqual(self.api.events, ["start", "end"])
        self.assertFalse(self.line.locked())

    def test_failed_greeting_releases_line(self):
        self.api.speech = lambda _: (_ for _ in ()).throw(RuntimeError("voice unavailable"))
        with self.assertRaises(RuntimeError):
            self.phone.start("100")
        self.assertEqual(self.api.events, ["start", "end"])
        self.assertFalse(self.line.locked())

    def test_abandoned_call_expires(self):
        now = [0]
        self.phone.clock = lambda: now[0]
        self.phone.start("100")
        now[0] = 121
        self.phone.expire()
        self.assertEqual(self.api.events, ["start", "end"])
        self.assertFalse(self.line.locked())

    def test_partials_are_live_but_never_submit_a_booking(self):
        call = self.phone.start("100")
        result = self.phone.partial(call["call"], bytes(16000), 1)
        self.assertIn("reception", result["text"])
        snapshot = self.phone.snapshot()
        self.assertTrue(snapshot["active"])
        self.assertEqual(snapshot["partial"], result["text"])
        self.assertNotIn("token", snapshot)
        self.assertNotIn("session", snapshot)
        self.assertEqual(self.api.events, ["start"])
        self.phone.turn(call["call"], pcm=bytes(16000), utterance=1)
        self.assertTrue(self.phone.partial(call["call"], bytes(16000), 1)["stale"])
        self.assertEqual(self.api.events, ["start", "ask"])
        self.phone.end(call["call"])

    def test_duplicate_and_older_audio_segments_never_repeat_booking_actions(self):
        call = self.phone.start("100")
        try:
            self.phone.turn(call["call"], pcm=bytes(16000), utterance=1)
            for segment in (1,):
                with self.assertRaises(PhoneError) as caught:
                    self.phone.turn(call["call"], pcm=bytes(16000), utterance=segment)
                self.assertEqual(caught.exception.status, 409)
            self.phone.turn(call["call"], pcm=bytes(16000), utterance=2)
            with self.assertRaises(PhoneError):
                self.phone.turn(call["call"], pcm=bytes(16000), utterance=1)
            self.assertEqual(self.api.events.count("ask"), 2)
            self.assertEqual(len(self.phone.snapshot()["transcripts"]), 5)
        finally:
            self.phone.end(call["call"])

    def test_audio_requires_a_positive_segment_identifier(self):
        call = self.phone.start("100")
        try:
            for segment in (0, -1, True, "1", 10001):
                with self.assertRaises(PhoneError):
                    self.phone.turn(call["call"], pcm=bytes(16000), utterance=segment)
            self.assertEqual(self.api.events, ["start"])
        finally:
            self.phone.end(call["call"])

    def test_audio_retry_after_failed_reply_does_not_resubmit_booking(self):
        call = self.phone.start("100")
        def failed_voice(_):
            raise RuntimeError("Voice failed after the booking request")
        self.api.speech = failed_voice
        try:
            with self.assertRaises(RuntimeError):
                self.phone.turn(call["call"], pcm=bytes(16000), utterance=1)
            with self.assertRaises(PhoneError) as caught:
                self.phone.turn(call["call"], pcm=bytes(16000), utterance=1)
            self.assertEqual(caught.exception.status, 409)
            self.assertEqual(self.api.events.count("ask"), 1)
        finally:
            self.phone.end(call["call"])

    def test_live_transcript_masks_phone_and_code_and_heartbeat_tracks_mute(self):
        call = self.phone.start("100")
        self.phone.lookup(call["call"])["step"] = "otp"
        result = self.phone.partial(call["call"], bytes(16000), 1)
        self.assertEqual(result["text"], "Verification code entered")
        self.phone.turn(call["call"], text="123456")
        self.assertEqual(self.phone.snapshot()["transcripts"][-2]["text"], "Verification code entered")
        state = self.phone.state(call["call"], dict(phase="listening", muted=True))
        self.assertTrue(state["muted"])
        self.phone.end(call["call"])
        self.assertFalse(self.phone.snapshot()["active"])

    def test_late_partial_cannot_overwrite_a_final_turn(self):
        entered, proceed = threading.Event(), threading.Event()
        def recognize(pcm):
            entered.set()
            self.assertTrue(proceed.wait(3))
            return "A stale draft"
        self.phone.recognizer.transcribe = recognize
        call = self.phone.start("100")
        results = []
        worker = threading.Thread(target=lambda: results.append(self.phone.partial(call["call"],bytes(16000),1)))
        worker.start()
        self.assertTrue(entered.wait(2))
        self.phone.turn(call["call"],text="hours",utterance=1)
        proceed.set()
        worker.join(3)
        self.assertTrue(results[0]["stale"])
        self.assertEqual(self.phone.snapshot()["partial"], "")
        self.phone.end(call["call"])

    def test_late_mute_update_cannot_override_newer_unmute(self):
        call = self.phone.start("100")
        self.phone.state(call["call"], dict(phase="listening", muted=False, sequence=2))
        state = self.phone.state(call["call"], dict(phase="listening", muted=True, sequence=1))
        self.assertFalse(state["muted"])
        self.phone.end(call["call"])

    def test_hangup_finishes_pending_mutation_before_cleanup(self):
        entered, proceed = threading.Event(), threading.Event()

        def ask(session, text):
            entered.set()
            if not proceed.wait(3):
                raise TimeoutError()
            self.api.events.append("booking-finished")
            return dict(reply="Confirmed")

        self.api.ask = ask
        call = self.phone.start("100")
        turn = threading.Thread(target=lambda: self.phone.turn(call["call"], text="Confirm"))
        turn.start()
        self.assertTrue(entered.wait(2))
        end = threading.Thread(target=lambda: self.phone.end(call["call"]))
        end.start()
        proceed.set()
        turn.join(3)
        end.join(3)
        self.assertFalse(turn.is_alive() or end.is_alive())
        self.assertEqual(self.api.events, ["start", "booking-finished", "end"])
        self.assertFalse(self.line.locked())


class HTTPTests(unittest.TestCase):
    def test_status_requires_the_laptop_backend(self):
        self.assertEqual(self.request("GET", "/api/status")[0], 200)
        self.api.request = lambda _: (_ for _ in ()).throw(ConnectionError())
        status, body, _ = self.request("GET", "/api/status")
        self.assertEqual(status, 503)
        self.assertIn(b'"ready": false', body)

    def setUp(self):
        self.api = API()
        self.phone = WebPhone(self.api, Recognizer(), threading.Lock())
        self.server = make_server("127.0.0.1", 0, self.phone)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, method, path, body=None, headers=None):
        connection = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            connection.request(method, path, body, headers or {})
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def test_public_assets_and_no_staff_or_database_routes(self):
        for path in ("/", "/phone.js", "/microphone.js", "/phone.css", "/manifest.webmanifest"):
            status, _, headers = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        for path in ("/api/records", "/api/desk", "/../bridge.py", "/ca.key"):
            self.assertEqual(self.request("GET", path)[0], 404)

    def test_cross_origin_and_oversized_audio_are_rejected(self):
        status, _, _ = self.request("POST", "/api/start", b'{"number":"100"}',
                                    {"Content-Type": "application/json", "Origin": "https://another-site.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("POST", "/api/audio", b"", {"Content-Type": "audio/pcm", "Content-Length": str(MAX_AUDIO + 1)})
        self.assertEqual(status, 413)
        self.assertEqual(self.api.events, [])

    def test_real_http_start_text_audio_and_end(self):
        import json
        status, body, _ = self.request("POST", "/api/start", b'{"number":"100"}', {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        token = json.loads(body)["call"]
        for path, body, mime in (("/api/text", b'{"text":"hours"}', "application/json"),
                                 ("/api/audio", bytes(16000), "audio/pcm")):
            status, _, _ = self.request("POST", path, body, {"Content-Type": mime, "X-Vani-Call": token, "X-Vani-Utterance": "1"})
            self.assertEqual(status, 200)
        status, _, _ = self.request("POST", "/api/audio", bytes(16000),
                                    {"Content-Type": "audio/pcm", "X-Vani-Call": token, "X-Vani-Utterance": "1"})
        self.assertEqual(status, 409)
        status, _, _ = self.request("POST", "/api/end", b"{}", {"Content-Type": "application/json", "X-Vani-Call": token})
        self.assertEqual(status, 200)
        self.assertEqual(self.api.events, ["start", "ask", "ask", "end"])


class MultilingualCallTests(unittest.TestCase):
    def setUp(self):
        self.api = API()
        self.queries = []
        self.recognizer = Recognizer()
        self.phone = WebPhone(self.api, self.recognizer, threading.Lock())

        def ask(session, text):
            self.queries.append(text)
            if text == 'cancel':
                return dict(reply='Stopped. No changes were made.')
            return dict(step='doctor', reply='Which doctor or specialty?')
        self.api.ask = ask

    def test_actual_mishearings_require_a_separate_answer(self):
        token = self.phone.start('100')['call']
        self.phone.turn(token, text='book doctor')
        for i, word in enumerate(('pencil', 'tensile.', 'Can feel', 'Sil'), 1):
            self.recognizer.transcribe = lambda pcm: word
            answer = self.phone.turn(token, pcm=bytes(16000), utterance=i)
            self.assertIn('stop this request', answer['reply'])
            self.assertEqual(self.queries, ['book doctor'])
            if i < 4:
                self.assertIn('Which doctor', self.phone.turn(token, text='no')['reply'])
        self.phone.turn(token, text='yes')
        self.assertEqual(self.queries, ['book doctor', 'cancel'])

    def test_clarification_does_not_confirm_booking(self):
        token = self.phone.start('100')['call']
        self.phone.call['step'] = 'confirm'
        self.recognizer.transcribe = lambda pcm: 'Pencil'
        self.phone.turn(token, pcm=bytes(16000), utterance=1)
        self.phone.turn(token, text='repeat')
        self.phone.turn(token, text='confirm')
        self.phone.turn(token, text='no')
        self.assertEqual(self.queries, [])

    def test_language_is_per_call_and_cancel_stops_the_draft(self):
        for lang, greeting, stop in [('hi','नमस्ते','रद्द करो'), ('kn','ನಮಸ್ಕಾರ','ರದ್ದು ಮಾಡಿ'), ('en','CarePlus','cancel it')]:
            call = self.phone.start('100', lang)
            self.assertIn(greeting, call['reply'])
            self.assertEqual(self.phone.call['api'].language, lang)
            self.assertEqual(self.api.language, 'en')
            self.phone.turn(call['call'], text='book doctor')
            self.assertFalse(self.phone.turn(call['call'], text=stop)['requestActive'])
            self.assertEqual(self.queries[-1], 'cancel')
            self.phone.end(call['call'])
        with self.assertRaises(PhoneError):
            self.phone.start('100', 'invalid')

    def test_caller_repairs_and_acknowledgments(self):
        token = self.phone.start('100')['call']
        self.phone.turn(token, text='Great.')
        self.assertEqual(self.queries, [])
        self.phone.turn(token, text='book doctor')
        self.assertIn('heart specialist', self.phone.turn(token, text='I want hard speech specialist.')['reply'])
        self.phone.turn(token, text='yes')
        self.assertEqual(self.queries[-1], 'heart specialist')
        self.phone.call['step'] = 'purpose'
        self.assertIn('scheduled pickup', self.phone.turn(token, text="It's casual pickup.")['reply'])
        self.phone.turn(token, text='yes')
        self.assertEqual(self.queries[-1], 'scheduled')

    def test_kannada_details_and_negation(self):
        from server.telephony.dialogue import kannada_question
        self.assertIn('appointment', kannada_question('ನನಗೆ ಅಪಾಯಿಂಟ್ಮೆಂಟ್ ಬೇಕು', ''))
        self.assertEqual(kannada_question('ನಾಳೆ ಬೆಳಿಗ್ಗೆ ಹತ್ತು ಗಂಟೆಗೆ', 'time'), 'tomorrow 10 am')
        self.assertEqual(kannada_question('ನನ್ನ ಹೆಸರು ರವಿ ಕುಮಾರ್', 'name'), 'ರವಿ ಕುಮಾರ್')
        self.assertNotIn('cancel', kannada_question('ರದ್ದು ಮಾಡಬೇಡಿ', 'confirm'))


if __name__ == "__main__":
    unittest.main()
