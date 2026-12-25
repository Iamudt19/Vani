"""Asterisk AudioSocket -> local Whisper -> CarePlus HTTP -> Kokoro audio.

The listener is private to the Compose network. Speech is half duplex: callers
wait for the answer before speaking. No audio or transcript files are saved.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import deque
from dataclasses import dataclass, replace
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import struct
import threading
import time
import textwrap
from urllib.request import Request, build_opener, ProxyHandler
import uuid
import wave

LOG = logging.getLogger("vani.telephony")
RATE = 8000
FRAME_BYTES = 320  # 20ms, signed 16-bit little-endian mono
END_CALL = re.compile(r"^(?:end (?:the )?call|hang up|goodbye|bye|कॉल बंद करो)[.!।\s]*$", re.I)


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 9092
    api_url: str = "http://127.0.0.1:8770"
    language: str = "en"
    model: str = "base"
    model_cache: str | None = None
    vad_threshold: int = 350
    idle_seconds: float = 120
    call_seconds: float = 900
    transfer_dir: str | None = None

    @classmethod
    def environment(cls):
        return cls(
            host=os.getenv("VANI_PHONE_HOST", "127.0.0.1"),
            port=int(os.getenv("VANI_PHONE_PORT", "9092")),
            api_url=os.getenv("VANI_PHONE_API_URL", "http://127.0.0.1:8770").rstrip("/"),
            language=os.getenv("VANI_PHONE_LANGUAGE", "en"),
            model=os.getenv("VANI_WHISPER_MODEL", "base"),
            model_cache=os.getenv("VANI_WHISPER_CACHE"),
            vad_threshold=int(os.getenv("VANI_PHONE_VAD_THRESHOLD", "350")),
            transfer_dir=os.getenv("VANI_TRANSFER_DIR") or None,
        )


def packet(kind: int, payload: bytes = b"") -> bytes:
    return struct.pack("!BH", kind, len(payload)) + payload


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    kind, size = struct.unpack("!BH", await reader.readexactly(3))
    valid = ((kind == 0 and size == 0) or (kind == 1 and size == 16)
             or (kind == 3 and size == 1)
             or (kind == 0x10 and 0 < size <= 3200 and size % 2 == 0)
             or (kind == 0xFF and size <= 4))
    if not valid:
        raise ValueError("Unsupported AudioSocket frame")
    return kind, await reader.readexactly(size)


class SpeechBuffer:
    """Bounded energy gate with pre-roll, minimum speech and trailing silence."""
    def __init__(self, threshold: int = 350):
        self.threshold = threshold
        self.reset()

    def reset(self):
        self.pre_roll = deque(maxlen=10)
        self.audio = bytearray()
        self.voiced = 0
        self.silence = 0

    def push(self, pcm: bytes) -> bytes | None:
        samples = struct.unpack("<" + "h" * (len(pcm) // 2), pcm)
        rms = math.sqrt(sum(s * s for s in samples) / max(1, len(samples)))
        loud = rms >= self.threshold
        if not self.audio:
            self.pre_roll.append(pcm)
            if not loud:
                return None
            self.audio.extend(b"".join(self.pre_roll))
            self.pre_roll.clear()
        else:
            self.audio.extend(pcm)
        if loud:
            self.voiced += len(pcm)
            self.silence = 0
        else:
            self.silence += len(pcm)
        if self.silence >= int(RATE * 2 * .7) or len(self.audio) >= RATE * 2 * 15:
            result = bytes(self.audio) if self.voiced >= int(RATE * 2 * .18) else None
            self.reset()
            return result
        return None


class WhisperRecognizer:
    def __init__(self, settings: Settings, low_latency: bool = False):
        from faster_whisper import WhisperModel
        self.low_latency = low_latency
        self.indic = {}
        self.language = "en" if settings.language == "en" else "hi"
        self.model = WhisperModel(settings.model, device="cpu", compute_type="int8",
                                  download_root=settings.model_cache, cpu_threads=4)

    def phone_transcribe(self, pcm: bytes, lang: str, partial: bool) -> str:
        if lang in self.indic:
            import numpy as np
            from scipy.signal import resample_poly
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
            audio = resample_poly(samples, 2, 1).astype(np.float32)
            return self.indic[lang].recognize(audio, sample_rate=16000).strip()[:400]
        return self.transcribe(pcm, language="hi" if lang == "hinglish" else lang, partial=partial)

    def load_indic(self, cache):
        """Use dedicated CTC models. Only download public weights, never send speech."""
        import onnx_asr
        import onnxruntime as ort
        from huggingface_hub import snapshot_download
        for lang in ("hi", "kn"):
            folder = Path(cache or "/models") / "indic" / lang
            files = ["model.int8.onnx", "config.json", "vocab.txt"]
            try:
                if not all((folder / name).is_file() for name in files):
                    snapshot_download(f"OpenVoiceOS-Model-Exports/ai4bharat-indicconformer-{lang}-onnx",
                                      local_dir=folder, allow_patterns=files)
                options = ort.SessionOptions()
                options.intra_op_num_threads = 3
                self.indic[lang] = onnx_asr.load_model("nemo-conformer-ctc", path=folder,
                    quantization="int8", sess_options=options, providers=["CPUExecutionProvider"])
            except Exception as exc:
                LOG.warning("Using multilingual Whisper for %s (%s)", lang, type(exc).__name__)

    def transcribe(self, pcm: bytes, *, language=None, partial=False) -> str:
        import numpy as np
        from scipy.signal import resample_poly
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        audio = resample_poly(samples, 2, 1).astype(np.float32)
        options = {}
        if self.low_latency:
            options.update(best_of=1, temperature=0, without_timestamps=True)
            if language and not partial:
                options["hotwords"] = {
                    "en": "CarePlus, appointment, cancel, cardiologist, scheduled pickup, ambulance",
                    "hi": "केयर प्लस, अपॉइंटमेंट, रद्द, कैंसल, डॉक्टर, एम्बुलेंस",
                    "kn": "ಕೇರ್ ಪ್ಲಸ್, ಅಪಾಯಿಂಟ್ಮೆಂಟ್, ರದ್ದು, ವೈದ್ಯರು, ಆಂಬುಲೆನ್ಸ್",
                }[language]
        segments, _ = self.model.transcribe(audio, language=language or self.language,
                                           beam_size=3 if language and not partial else 1,
                                           condition_on_previous_text=False,
                                           vad_filter=not self.low_latency, **options)
        return " ".join(segment.text.strip() for segment in segments).strip()[:400]


def wav_to_pcm(data: bytes) -> bytes:
    import numpy as np
    from scipy.signal import resample_poly
    with wave.open(io.BytesIO(data), "rb") as audio:
        if audio.getnchannels() != 1 or audio.getsampwidth() != 2:
            raise ValueError("Voice endpoint must return mono PCM16 WAV")
        rate = audio.getframerate()
        if not 8000 <= rate <= 96000 or audio.getnframes() > rate * 180:
            raise ValueError("Invalid voice response duration or sample rate")
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
    divisor = math.gcd(rate, RATE)
    if rate != RATE:
        samples = resample_poly(samples.astype(np.float32), RATE // divisor, rate // divisor)
    return np.clip(np.rint(samples), -32768, 32767).astype("<i2").tobytes()


class CarePlusClient:
    def __init__(self, base_url: str, language: str, transfer: bool = False):
        self.base_url = base_url
        self.language = language
        self.transfer = transfer
        # Local requests must not go through a system HTTP proxy.
        self.opener = build_opener(ProxyHandler({}))

    def request(self, path: str, body: dict | None = None):
        request = Request(self.base_url + path,
                          data=json.dumps(body).encode() if body is not None else None,
                          headers={"Content-Type": "application/json"})
        with self.opener.open(request, timeout=45) as response:
            data = response.read(8 * 1024 * 1024 + 1)
            if len(data) > 8 * 1024 * 1024:
                raise ValueError("CarePlus response too large")
            return data if path == "/api/voice" else json.loads(data)

    def start(self, session: str):
        return self.request("/api/call", {"session": session})

    def end(self, session: str):
        return self.request("/api/end", {"session": session})

    def ask(self, session: str, text: str):
        return self.request("/api/ask", {"session": session, "question": text,
                           "lang": "en" if self.language == "kn" else self.language, "channel": "sip-demo", "sms": False,
                           "transfer": self.transfer})

    def transfer_outcome(self, session, reference, outcome):
        return self.request('/api/transfer',dict(session=session,reference=reference,outcome=outcome))

    def speech(self, text: str) -> bytes:
        voice = "af_heart" if self.language == "en" else "hf_alpha"
        # The HTTP voice endpoint accepts up to 600 characters per render.
        parts = [text[i:i + 550] for i in range(0, len(text), 550)]
        return b"".join(wav_to_pcm(self.request("/api/voice", {
            "text": part, "voice": voice, "speed": .9,
        })) for part in parts)

    def speech_wav(self, text: str) -> bytes:
        """Keep native voice quality for browsers; SIP still uses 8 kHz PCM."""
        voice = {'en': 'af_heart', 'kn': 'kn_soumya'}.get(self.language, 'hf_alpha')
        output = io.BytesIO()
        expected = None
        parts = textwrap.wrap(text, 550, break_on_hyphens=False)
        if not parts:
            raise ValueError('Voice text is empty')
        with wave.open(output, 'wb') as combined:
            for part in parts:
                data = self.request('/api/voice', dict(text=part, voice=voice, speed=1))
                with wave.open(io.BytesIO(data), 'rb') as audio:
                    format_ = (audio.getnchannels(), audio.getsampwidth(), audio.getframerate())
                    if format_[:2] != (1, 2) or not 8000 <= format_[2] <= 96000:
                        raise ValueError('Voice must return mono PCM16 WAV')
                    if audio.getnframes() > format_[2] * 180:
                        raise ValueError('Voice response too long')
                    if expected is None:
                        expected = format_
                        combined.setparams((*format_, 0, 'NONE', ''))
                    elif format_ != expected:
                        raise ValueError('Voice format changed between phrases')
                    else:
                        combined.writeframes(bytes(format_[2] // 10 * 2))
                    combined.writeframes(audio.readframes(audio.getnframes()))
        return output.getvalue()

    def health(self):
        capability = self.request('/api/telephony')
        if capability.get('channel') != 'sip-demo' or capability.get('sms') is not False or capability.get('payments') is not False:
            raise ValueError('Restart Vani to enable the telephone demo API')
        if self.transfer and capability.get('transfer')!='staff-summary-v1':
            raise ValueError('Restart Vani to enable reception transfers with summaries')
        records = self.request("/api/records")
        if not isinstance(records, dict) or "doctors" not in records:
            raise ValueError("CarePlus records endpoint unavailable")
        if not self.speech("Telephone connection ready."):
            raise ValueError("CarePlus voice endpoint returned no audio")


def telephone_reply(result: dict, language: str) -> str:
    text = str(result.get("reply") or "Please repeat that.")
    if result.get("step") == "otp":
        if code := result.get("otp"):
            digits = " ".join(str(code))
            text = (f"This is a demo code, not identity verification: {digits}. "
                    "Enter the six digits on your keypad, then press hash. Press star to clear."
                    if language == "en" else
                    f"यह डेमो कोड है, पहचान सत्यापन नहीं: {digits}। छह अंक दबाएँ, फिर हैश दबाएँ। स्टार से मिटाएँ।")
        else:
            text = ("Enter the six digit demo code, then press hash. Say resend code to hear it again."
                    if language == "en" else "छह अंकों का डेमो कोड डालें, फिर हैश दबाएँ।")
    elif result.get("step") in ("mobile", "age", "days"):
        text += (" You can use your keypad and press hash to submit."
                 if language == "en" else " कीपैड से अंक डालकर हैश दबा सकते हैं।")
    if result.get("booking"):
        text += (" Payment is at reception for this telephone demo."
                 if language == "en" else "इस फोन डेमो में भुगतान रिसेप्शन पर होगा।")
    return text


class PhoneCall:
    def __init__(self, reader, writer, api, recognizer, settings, call_id=None):
        self.reader, self.writer = reader, writer
        self.api, self.recognizer, self.settings = api, recognizer, settings
        self.session = "sip-" + str(uuid.uuid4())
        self.queue = asyncio.Queue(maxsize=1)
        self.busy = True
        self.closed = False
        self.pending = set()
        self.last_reply = ""
        self.step = ""
        self.digits = ""
        self.buffer = SpeechBuffer(settings.vad_threshold)
        self.ready_at = 0.0
        self.started = self.last_input = time.monotonic()
        self.call_id = str(uuid.UUID(call_id)) if call_id else str(uuid.uuid4())
        self.dispatched = False
        self.transfer_reference = None

    def transfer_path(self, suffix):
        return Path(self.settings.transfer_dir) / (self.call_id + suffix)

    def remove_transfer_files(self):
        if self.settings.transfer_dir:
            for suffix in ('.json', '.json.tmp', '.accepted', '-summary.wav', '-unavailable.wav'):
                self.transfer_path(suffix).unlink(missing_ok=True)

    async def prepare_transfer(self, transfer):
        """Render before publishing: Asterisk must never dial without the summary."""
        if not self.settings.transfer_dir:raise ValueError('Reception transfer is not configured')
        Path(self.settings.transfer_dir).mkdir(parents=True, exist_ok=True)
        fallback=('Reception is unavailable right now. Your request and summary remain in the staff queue. Please call reception again later. Goodbye.'
                  if self.settings.language=='en' else
                  'रिसेप्शन अभी उपलब्ध नहीं है। आपका अनुरोध और सारांश स्टाफ की सूची में है। कृपया बाद में फिर कॉल करें। धन्यवाद।')
        for suffix,text in (('-summary.wav',transfer['summary']),('-unavailable.wav',fallback)):
            pcm=await self.api_call('speech',text)
            if not pcm:raise ValueError('Transfer audio is empty')
            with wave.open(str(self.transfer_path(suffix)), 'wb') as audio:
                audio.setparams((1,2,RATE,0,'NONE',''))
                audio.writeframes(pcm)

    async def dispatch_transfer(self, transfer):
        await self.api_call('transfer_outcome',self.session,transfer['reference'],'Ringing')
        payload=dict(session=self.session,reference=transfer['reference'])
        self.transfer_path('.json.tmp').write_text(json.dumps(payload))
        self.transfer_path('.json.tmp').replace(self.transfer_path('.json'))
        self.dispatched=True

    async def api_call(self, method: str, *args):
        # A cancelled coroutine cannot cancel a running HTTP request. Track it so
        # cleanup runs AFTER a pending booking mutation has finished.
        job = asyncio.create_task(asyncio.to_thread(getattr(self.api, method), *args))
        self.pending.add(job)
        job.add_done_callback(self.pending.discard)
        return await asyncio.shield(job)

    async def speak(self, text: str):
        audio = await self.api_call("speech", text)
        if self.closed:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time()
        for offset in range(0, len(audio), FRAME_BYTES):
            if self.closed:
                return
            frame = audio[offset:offset + FRAME_BYTES].ljust(FRAME_BYTES, b"\0")
            self.writer.write(packet(0x10, frame))
            await self.writer.drain()
            deadline = max(deadline + .02, loop.time())
            await asyncio.sleep(max(0, deadline - loop.time()))
        self.ready_at = time.monotonic() + .3  # Let speaker echo subside.

    async def submit(self, item):
        if self.busy or not self.queue.empty():
            return
        self.busy = True
        self.last_input = time.monotonic()
        self.buffer.reset()
        self.digits = ""
        self.queue.put_nowait(item)

    async def receive(self):
        partial = bytearray()
        while not self.closed:
            now = time.monotonic()
            if now - self.started > self.settings.call_seconds:
                return
            if not self.busy and now - self.last_input > self.settings.idle_seconds:
                return
            kind, data = await asyncio.wait_for(read_packet(self.reader), timeout=30)
            if kind in (0, 0xFF):
                return
            if kind == 1:
                raise ValueError("Duplicate AudioSocket identifier")
            if self.busy or time.monotonic() < self.ready_at:
                partial.clear()
                continue
            if kind == 3:
                digit = data.decode("ascii")
                if digit == "*":
                    self.digits = ""
                elif digit == "#" and self.digits:
                    if self.step in ("otp", "mobile", "age", "days"):
                        await self.submit(("text", self.digits))
                    else:
                        self.digits = ""
                elif digit.isascii() and digit.isdigit() and len(self.digits) < 10:
                    self.digits += digit
                    self.last_input = time.monotonic()
                continue
            partial.extend(data)
            while len(partial) >= FRAME_BYTES:
                frame = bytes(partial[:FRAME_BYTES])
                del partial[:FRAME_BYTES]
                if audio := self.buffer.push(frame):
                    await self.submit(("audio", audio))
                    partial.clear()
                    break

    async def respond(self):
        await self.api_call("start", self.session)
        greeting = ("Hello. I am Vani, the AI receptionist for the CarePlus hospital demo. "
                    "Use fictional details. SMS, payments and emergency dispatch are disabled. "
                    "Please wait until I finish speaking before you reply. How can I help?"
                    if self.settings.language == "en" else
                    "नमस्ते। मैं वाणी, केयर प्लस अस्पताल की एआई डेमो रिसेप्शनिस्ट हूँ। "
                    "काल्पनिक जानकारी दें। एसएमएस, ऑनलाइन भुगतान और आपातकालीन सहायता उपलब्ध नहीं है। "
                    "मेरे बोलने के बाद बोलें। मैं आपकी क्या मदद कर सकती हूँ?")
        self.last_reply = greeting
        await self.speak(greeting)
        self.busy = False
        while not self.closed:
            kind, value = await self.queue.get()
            if kind == "audio":
                text = await asyncio.to_thread(self.recognizer.transcribe, value)
            else:
                text = value
            if self.closed:
                return
            if not text:
                reply = "Please repeat that." if self.settings.language == "en" else "फिर से बोलें।"
            elif END_CALL.fullmatch(text.strip()):
                await self.speak("Goodbye." if self.settings.language == "en" else "धन्यवाद।")
                return
            elif text.lower().strip(" .!?") in ("repeat", "repeat that", "फिर से बोलो"):
                reply = self.last_reply
            else:
                result = await self.api_call("ask", self.session, text[:400])
                self.step = result.get("step", "")
                reply = telephone_reply(result, self.settings.language)
                if transfer := result.get('transfer'):
                    self.transfer_reference=transfer['reference']
                    try:
                        await self.prepare_transfer(transfer)
                        await self.speak(reply)
                        await self.dispatch_transfer(transfer)
                        return  # AudioSocket returns to Asterisk's reception Dial().
                    except Exception:
                        self.remove_transfer_files()
                        try:await self.api_call('transfer_outcome',self.session,transfer['reference'],'Failed')
                        except Exception:LOG.warning('Could not update transfer outcome')
                        self.transfer_reference=None
                        reply=('I could not connect reception. Your request and summary are saved for staff. You can keep speaking with me.'
                               if self.settings.language=='en' else 'रिसेप्शन से नहीं जुड़ सकी। आपका अनुरोध और सारांश दर्ज है। आप मुझसे बात जारी रख सकते हैं।')
            self.last_reply = reply
            await self.speak(reply)
            self.busy = False
            self.last_input = time.monotonic()

    async def run(self):
        tasks = [asyncio.create_task(self.receive()), asyncio.create_task(self.respond())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            self.closed = True
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self.pending:
                await asyncio.gather(*tuple(self.pending), return_exceptions=True)
            if not self.dispatched:
                self.remove_transfer_files()
                if self.transfer_reference:
                    try:await self.api_call('transfer_outcome',self.session,self.transfer_reference,'Cancelled')
                    except Exception:LOG.warning('Could not close cancelled transfer')
            try:
                await self.api_call("end", self.session)
            except Exception:
                LOG.warning("Could not close CarePlus session; holds expire automatically")
            if self.dispatched:
                self.writer.write(packet(0))  # Normal AudioSocket exit continues the dialplan.
                await self.writer.drain()
            self.writer.close()
            await self.writer.wait_closed()


class PhoneServer:
    """One active call at a time, matching the local CarePlus demo's scope."""
    def __init__(self, settings, api, recognizer):
        self.settings, self.api, self.recognizer = settings, api, recognizer
        self.active = False
        self.line_lock = threading.Lock()

    async def handle(self, reader, writer):
        if not self.line_lock.acquire(blocking=False):
            writer.close()
            await writer.wait_closed()
            return
        self.active = True
        try:
            kind, data = await asyncio.wait_for(read_packet(reader), timeout=5)
            if kind != 1:
                raise ValueError("AudioSocket must begin with a UUID")
            # The remote UUID is checked but never trusted as a booking session.
            call_id=str(uuid.UUID(bytes=data))
            await PhoneCall(reader, writer, self.api, self.recognizer, self.settings, call_id).run()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as exc:
            # No patient speech, identifiers, OTPs or provider response bodies.
            LOG.warning("Telephone call closed (%s)", type(exc).__name__)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass
            finally:
                self.active = False
                self.line_lock.release()


async def serve(settings: Settings, api, recognizer):
    phone = PhoneServer(settings, api, recognizer)
    web_server = None
    if web_port := int(os.getenv("VANI_WEBPHONE_PORT", "0")):
        from .webphone import WebPhone, start_webphone
        web_api = CarePlusClient(settings.api_url, settings.language, transfer=False)
        web_model = os.getenv('VANI_WEBPHONE_MODEL') or 'base'
        if web_model.endswith('.en'):
            raise ValueError('The web phone requires a multilingual Whisper model')
        web_recognizer = WhisperRecognizer(replace(settings, model=web_model), low_latency=True)
        web_recognizer.load_indic(settings.model_cache)
        # Warm inference before accepting calls, rather than delaying the first word.
        web_recognizer.transcribe(bytes(RATE * 2))
        web_server = start_webphone(settings.host, web_port,
                                   WebPhone(web_api, web_recognizer, phone.line_lock))
        LOG.info("Direct audio calling ready on port %s", web_port)
    server = await asyncio.start_server(phone.handle, settings.host, settings.port)
    LOG.info("Telephone bridge ready on port %s; dial extension 100", settings.port)
    try:
        async with server:
            await server.serve_forever()
    finally:
        if web_server:
            web_server.shutdown()
            web_server.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check CarePlus records and voice, then exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = Settings.environment()
    if settings.language not in ("en", "hi", "hinglish"):
        parser.error("VANI_PHONE_LANGUAGE must be en, hi or hinglish")
    api = CarePlusClient(settings.api_url, settings.language, transfer=bool(settings.transfer_dir))
    try:
        api.health()
        if args.check:
            print("CarePlus records and telephone audio: ready")
            return
        LOG.info("Loading local Whisper model; first run downloads the model")
        recognizer = WhisperRecognizer(settings)
        asyncio.run(serve(settings, api, recognizer))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        raise SystemExit(f"Telephone bridge unavailable ({type(exc).__name__}). "
                         "Restart Vani with the updated telephone API; check the API URL, "
                         "telephony dependencies and model download.") from None


if __name__ == "__main__":
    main()
