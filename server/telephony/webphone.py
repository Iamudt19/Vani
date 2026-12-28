"""Direct microphone calling, sharing the local SIP bridge's model and line.

Only the caller API is exposed here; the staff/database API stays on localhost.
Audio is bounded PCM16 mono at 8 kHz and exists only in memory.
"""
from __future__ import annotations

import base64
from copy import copy
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import threading
import time

from .bridge import END_CALL
from .dialogue import greeting, interpret, local, spoken_reply
from server.voice.language import detect_language

ASSETS = Path(__file__).with_name("webphone")
MAX_AUDIO = 8000 * 2 * 15


class PhoneError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class WebPhone:
    def __init__(self, api, recognizer, line_lock, clock=time.monotonic):
        self.api, self.recognizer, self.line_lock = api, recognizer, line_lock
        self.clock = clock
        self.state_lock = threading.Lock()
        self.recognizer_lock = threading.Lock()
        self.call = None
        self.view = dict(id="", active=False, phase="idle", transcripts=[], partial="", muted=False,
                         started=0, transcriptionMs=0, revision=0)

    def update(self, **changes):
        with self.state_lock:
            self.view.update(changes)
            self.view["revision"] += 1

    def snapshot(self):
        with self.state_lock:
            return dict(self.view, transcripts=[dict(row) for row in self.view["transcripts"]])

    def message(self, role, text):
        with self.state_lock:
            self.view["transcripts"] = (self.view["transcripts"] + [dict(
                id=secrets.token_hex(6), role=role, text=text, ts=int(time.time()*1000))])[-100:]
            self.view["partial"] = ""
            self.view["revision"] += 1

    def display_question(self, call, text):
        return "Verification code entered" if call.get("step") == "otp" else (
            "Mobile number provided" if call.get("step") == "mobile" else text)

    def start(self, number, language=None):
        lang = self.api.language if language is None else language
        if lang not in ("en", "hi", "kn", "hinglish"):
            raise PhoneError("Choose English, Hindi or Kannada.")
        api = self.api
        if lang != api.language:
            # Running bridge as __main__ creates a different class identity.
            # A shallow copy shares the HTTP opener but not the language setting.
            api = copy(api)
            api.language = lang
        if number != "100":
            raise PhoneError("Dial 100 to reach Vani. Other numbers are not connected.")
        with self.state_lock:
            if self.call is not None or not self.line_lock.acquire(blocking=False):
                raise PhoneError("Vani is on another call. Please try again shortly.", 409)
            now = self.clock()
            call = dict(lang=lang, api=api, token=secrets.token_urlsafe(32), session="web-" + secrets.token_hex(16),
                        lock=threading.Lock(), closing=False, started=now, seen=now, reply="", step="", finalized=0, state_sequence=0)
            self.call = call
            self.view = dict(id=secrets.token_hex(8), active=True, phase="connecting", transcripts=[], partial="",
                             muted=False, started=int(time.time()*1000), transcriptionMs=0, revision=self.view["revision"]+1)
        with call["lock"]:
            try:
                api.start(call["session"])
                call["prompt"] = greeting(lang)
                result = self.response(call, call["prompt"])
                return dict(result, call=call["token"])
            except Exception:
                self.close_locked(call)
                raise

    def lookup(self, token):
        with self.state_lock:
            call = self.call
            if not call or not isinstance(token, str) or not secrets.compare_digest(token, call["token"]):
                raise PhoneError("This call has ended. Dial 100 to start again.", 410)
            return call

    def response(self, call, reply, ended=False):
        self.message("assistant", reply)
        self.update(phase="thinking")
        voice_start = self.clock()
        audio = call["api"].speech_wav(reply)
        timing = call.pop("turn_timing", None)
        metrics = {}
        if timing:
            start, acquired, recognized = timing
            metrics = dict(queue=round((acquired-start)*1000),
                           recognition=round((recognized-acquired)*1000),
                           answer=round((voice_start-recognized)*1000),
                           voice=round((self.clock()-voice_start)*1000))
        call["reply"] = reply
        self.update(phase="speaking" if not ended else "ended", timingMs=metrics)
        extended = call["step"] in ("name", "mobile", "otp", "email", "email-confirm", "pickup", "destination")
        return dict(timingMs=metrics, extendedPause=extended, reply=reply,
                    requestActive=bool(call["step"]), audio=base64.b64encode(audio).decode(), ended=ended)

    def recognize(self, call, pcm, partial=False):
        if hasattr(self.recognizer, "phone_transcribe"):
            return self.recognizer.phone_transcribe(pcm, call["lang"], partial)
        return self.recognizer.transcribe(pcm)

    def partial(self, token, pcm, utterance):
        call = self.lookup(token)
        if not isinstance(utterance, int) or not 1 <= utterance <= 10000:
            raise PhoneError("Invalid speech segment.")
        if not 8000 <= len(pcm) <= MAX_AUDIO or len(pcm) % 2:
            raise PhoneError("Invalid audio length.")
        if call["closing"] or utterance <= call["finalized"]:
            return dict(text="", stale=True)
        if not self.recognizer_lock.acquire(blocking=False):
            raise PhoneError("Transcription busy.", 409)
        try:
            started = self.clock()
            text = self.recognize(call, pcm, partial=True)
            elapsed = round((self.clock()-started)*1000)
            call["seen"] = self.clock()
            display = self.display_question(call, text)
            with self.state_lock:
                if call["closing"] or utterance <= call["finalized"]:
                    return dict(text="", stale=True)
                self.view.update(partial=display, phase="listening", transcriptionMs=elapsed)
                self.view["revision"] += 1
            return dict(text=display, ms=elapsed)
        finally:
            self.recognizer_lock.release()

    def state(self, token, data=None):
        call = self.lookup(token)
        call["seen"] = self.clock()
        if data:
            phase = data.get("phase")
            if phase not in ("listening", "speaking", "thinking") or not isinstance(data.get("muted"), bool):
                raise PhoneError("Invalid call state.")
            sequence = data.get('sequence', call['state_sequence'] + 1)
            if not isinstance(sequence, int) or sequence < 1:
                raise PhoneError("Invalid state sequence.")
            with self.state_lock:
                if sequence > call['state_sequence']:
                    call['state_sequence'] = sequence
                    self.view.update(phase=phase, muted=data['muted'])
                    self.view['revision'] += 1
        return self.snapshot()

    def turn(self, token, *, pcm=None, text=None, utterance=0):
        if (pcm is None) == (text is None):
            raise PhoneError("Provide audio or a text message.")
        if pcm is not None and (not 320 <= len(pcm) <= MAX_AUDIO or len(pcm) % 2):
            raise PhoneError("Please speak for up to 15 seconds, then pause.")
        if text is not None and (not isinstance(text, str) or not 0 < len(text.strip()) <= 400):
            raise PhoneError("Enter a message of up to 400 characters.")
        call = self.lookup(token)
        if not call["lock"].acquire(blocking=False):
            raise PhoneError("Please wait for Vani's reply.", 409)
        try:
            if call["closing"]:
                raise PhoneError("This call has ended.", 410)
            call["seen"] = self.clock()
            minimum = 1 if pcm is not None else 0
            if type(utterance) is not int or not minimum <= utterance <= 10000:
                raise PhoneError("Invalid speech segment.")
            with self.state_lock:
                if utterance > 0 and utterance <= call["finalized"]:
                    raise PhoneError("This speech segment was already submitted. Check the last reply before continuing.", 409)
                # Reserve before recognition or booking: even a failed audio reply
                # must not let a retry run a potentially completed mutation again.
                call["finalized"] = max(call["finalized"], utterance)
                self.view.update(phase="thinking", partial="")
                self.view["revision"] += 1
            started = self.clock()
            if pcm is not None:
                with self.recognizer_lock:
                    acquired = self.clock()
                    question = self.recognize(call, pcm)
                self.update(transcriptionMs=round((self.clock()-started)*1000))
            else:
                acquired = started
                question = text.strip()
            if call["closing"]:
                raise PhoneError("This call has ended.", 410)
            call["turn_timing"] = (started, acquired, self.clock())
            lang = detect_language(question, call["lang"])
            if lang != call["lang"]:
                call["lang"] = lang
                call["api"] = copy(call["api"])
                call["api"].language = lang
            if not question:
                return self.response(call, local(lang, "Sorry, could you say that again?",
                    "माफ़ कीजिए, फिर से कहेंगे?", "ಕ್ಷಮಿಸಿ, ಇನ್ನೊಮ್ಮೆ ಹೇಳುತ್ತೀರಾ?"))
            self.message("user", self.display_question(call, question))
            if END_CALL.fullmatch(question) or question.strip(" .।") in ("ಕರೆ ಮುಗಿಸಿ", "ಕರೆ ನಿಲ್ಲಿಸಿ", "कॉल काट दो"):
                result = self.response(call, local(lang, "Goodbye.", "धन्यवाद, नमस्ते।", "ಧನ್ಯವಾದಗಳು. ನಮಸ್ಕಾರ."), ended=True)
                self.close_locked(call)
                return result
            query, direct = interpret(call, question, pcm is not None)
            if direct:
                return self.response(call, direct)
            result = call["api"].ask(call["session"], query[:400])
            call["step"] = result.get("step", "")
            reply = spoken_reply(result, lang)
            call["prompt"] = reply
            return self.response(call, reply)
        finally:
            call["seen"] = self.clock()
            call["lock"].release()

    def close_locked(self, call):
        call["closing"] = True
        try:
            call["api"].end(call["session"])
        finally:
            with self.state_lock:
                if self.call is call:
                    self.call = None
                    self.line_lock.release()
                    self.view.update(active=False, phase="ended", partial="")
                    self.view["revision"] += 1

    def end(self, token):
        call = self.lookup(token)
        call["closing"] = True
        # Complete an in-flight booking mutation before releasing its draft hold.
        with call["lock"]:
            with self.state_lock:
                if self.call is not call:
                    return
            self.close_locked(call)

    def expire(self):
        with self.state_lock:
            call = self.call
            expired = call and (self.clock() - call["seen"] > 120 or
                                self.clock() - call["started"] > 900)
        if expired:
            self.end(call["token"])


def make_server(host, port, phone):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass  # No caller data, request bodies or tokens in access logs.

        def send(self, body, mime="application/json", status=200):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Permissions-Policy", "microphone=(self), camera=()")
            self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; media-src 'self' blob:; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def payload(self, data, status=200):
            self.send(json.dumps(data).encode(), status=status)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/api/status":
                try:
                    capability = phone.api.request('/api/telephony')
                    if capability.get('channel') != 'sip-demo':
                        raise ValueError('Telephone API unavailable')
                except Exception:
                    return self.payload(dict(ready=False, error='Vani on the laptop is offline.'), 503)
                return self.payload(dict(ready=True, number="100"))
            if path == "/api/monitor":
                return self.payload(phone.snapshot())
            names = {"/": "index.html", "/phone.js": "phone.js", "/phone.css": "phone.css",
                     "/microphone.js": "microphone.js", "/manifest.webmanifest": "manifest.webmanifest",
                     "/icon.svg": "icon.svg", "/sw.js": "sw.js",
                     "/icon-192.png": "icon-192.png", "/icon-512.png": "icon-512.png"}
            if path not in names:
                return self.payload(dict(error="Not found"), 404)
            file = ASSETS / names[path]
            types = {".html": "text/html; charset=utf-8", ".js": "text/javascript",
                     ".css": "text/css", ".svg": "image/svg+xml", ".webmanifest": "application/manifest+json",
                     ".png": "image/png"}
            self.send(file.read_bytes(), types[file.suffix])

        def do_POST(self):
            try:
                origin = self.headers.get("Origin")
                host = self.headers.get("Host", "")
                if origin and origin not in ("http://" + host, "https://" + host):
                    raise PhoneError("Open the Vani calling page directly.", 403)
                self.connection.settimeout(15)
                size = int(self.headers.get("Content-Length", "0"))
                audio = self.path in ("/api/audio", "/api/partial")
                if not 0 < size <= (MAX_AUDIO if audio else 2048):
                    raise PhoneError("Request too large or empty.", 413)
                mime = self.headers.get_content_type()
                if mime != ("audio/pcm" if audio else "application/json"):
                    raise PhoneError("Unsupported request format.", 415)
                body = self.rfile.read(size)
                if len(body) != size:
                    raise PhoneError("Incomplete request.")
                data = {} if audio else json.loads(body)
                if not isinstance(data, dict):
                    raise PhoneError("Invalid request.")
                token = self.headers.get("X-Vani-Call", "")
                utterance = int(self.headers.get("X-Vani-Utterance", "0"))
                if self.path == "/api/start":
                    return self.payload(phone.start(data.get("number"), data.get("language")))
                if self.path == "/api/end":
                    phone.end(token)
                    return self.payload(dict(ended=True))
                if self.path == "/api/audio":
                    return self.payload(phone.turn(token, pcm=body, utterance=utterance))
                if self.path == "/api/partial":
                    return self.payload(phone.partial(token, body, utterance))
                if self.path == "/api/state":
                    return self.payload(phone.state(token, data))
                if self.path == "/api/text":
                    return self.payload(phone.turn(token, text=data.get("text")))
                return self.payload(dict(error="Not found"), 404)
            except PhoneError as exc:
                self.payload(dict(error=str(exc)), exc.status)
            except (ValueError, TypeError):
                self.payload(dict(error="Invalid request."), 400)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                self.payload(dict(error="Vani could not complete the request. Check Reception before retrying a booking."), 503)

    return ThreadingHTTPServer((host, port), Handler)


def start_webphone(host, port, phone):
    server = make_server(host, port, phone)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def cleanup():
        while True:
            time.sleep(5)
            try:
                phone.expire()
            except Exception:
                pass

    threading.Thread(target=cleanup, daemon=True).start()
    return server
