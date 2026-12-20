"""Offline protocol, call lifecycle and real CarePlus HTTP contract checks."""
import asyncio
import importlib
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server.telephony.bridge import (
    CarePlusClient, PhoneServer, Settings, SpeechBuffer, packet, read_packet,
    telephone_reply, wav_to_pcm,
)
from scripts.phone import configure
from server.telephony.colima_udp import encode as relay_frame, read_frame as read_relay_frame, MAGIC

QUIET = bytes(320)
VOICE = struct.pack("<160h", *([1800, -1800] * 80))


class AudioTests(unittest.TestCase):
    def test_only_sustained_speech_completes_a_turn(self):
        gate = SpeechBuffer()
        self.assertTrue(all(gate.push(QUIET) is None for _ in range(100)))
        gate.push(VOICE)  # A click is not a spoken command.
        self.assertTrue(all(gate.push(QUIET) is None for _ in range(40)))
        for _ in range(12):
            gate.push(VOICE)
        completed = [gate.push(QUIET) for _ in range(36)]
        self.assertEqual(sum(item is not None for item in completed), 1)

    def test_continuous_speech_is_bounded(self):
        gate = SpeechBuffer()
        completed = [gate.push(VOICE) for _ in range(800)]
        self.assertEqual(sum(item is not None for item in completed), 1)
        self.assertLessEqual(max(len(item) for item in completed if item), 240000)

    def test_voice_resampling_preserves_duration_and_rejects_stereo(self):
        output = io.BytesIO()
        with wave.open(output, "wb") as audio:
            audio.setparams((1, 2, 24000, 0, "NONE", ""))
            audio.writeframes(struct.pack("<24000h", *([2000] * 24000)))
        pcm = wav_to_pcm(output.getvalue())
        self.assertEqual(len(pcm), 16000)
        output = io.BytesIO()
        with wave.open(output, "wb") as audio:
            audio.setparams((2, 2, 8000, 0, "NONE", ""))
            audio.writeframes(bytes(320))
        with self.assertRaises(ValueError):
            wav_to_pcm(output.getvalue())

    def test_demo_code_is_spoken_with_keypad_instructions(self):
        reply = telephone_reply(dict(step="otp", otp="123456", reply="See caller panel"), "en")
        self.assertIn("1 2 3 4 5 6", reply)
        self.assertIn("not identity verification", reply)
        self.assertNotIn("caller panel", reply)

    def test_configuration_retains_password_and_restricts_dialplan(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "phone with spaces"
            configure("192.168.1.42", runtime=runtime)
            first = json.loads((runtime / "account.json").read_text())
            configure("192.168.1.43", "hi", runtime)
            second = json.loads((runtime / "account.json").read_text())
            self.assertEqual(first["password"], second["password"])
            self.assertEqual(first['reception_password'],second['reception_password'])
            self.assertNotEqual(first['password'],first['reception_password'])
            self.assertEqual(second["server"], "192.168.1.43")
            self.assertEqual((runtime / "account.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual(runtime.stat().st_mode & 0o777, 0o700)
            dialplan = (runtime / "asterisk/extensions.conf").read_text()
            self.assertIn("AudioSocket(${VANI_UUID},bridge:9092)", dialplan)
            self.assertIn("/proc/sys/kernel/random/uuid", dialplan)
            self.assertEqual(dialplan.count('Dial('),1)
            self.assertIn('Dial(PJSIP/6002,25,rA(',dialplan)
            self.assertNotIn('${EXTEN}',dialplan)
            self.assertIn("VANI_PHONE_LANGUAGE=hi", (runtime / "compose.env").read_text())
            with self.assertRaises(ValueError):
                configure("8.8.8.8", runtime=runtime)
            with self.assertRaises(ValueError):
                configure("192.168.1.1\ncontext=outbound", runtime=runtime)


class FakeRecognizer:
    def transcribe(self, audio):
        return "Book a doctor appointment"


class FakeAPI:
    def __init__(self):
        self.events = []
        self.answers = []
        self.block_ask = False
        self.ask_started = threading.Event()
        self.release = threading.Event()

    def start(self, session):
        self.events.append(("start", session))

    def end(self, session):
        self.events.append(("end", session))

    def speech(self, text):
        return QUIET

    def ask(self, session, text):
        self.ask_started.set()
        if self.block_ask:
            self.release.wait(3)
        self.answers.append(text)
        self.events.append(("ask-finished", session))
        if len(self.answers) == 1:
            return dict(reply="Your mobile?", step="mobile")
        return dict(reply="Code", step="otp", otp="123456")


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_fragmented_headers_and_payloads(self):
        reader = asyncio.StreamReader()
        encoded = packet(0x10, VOICE)
        job = asyncio.create_task(read_packet(reader))
        for byte in encoded:
            reader.feed_data(bytes([byte]))
            await asyncio.sleep(0)
        self.assertEqual(await job, (0x10, VOICE))
        reader = asyncio.StreamReader()
        reader.feed_data(struct.pack("!BH", 0x10, 65535))
        with self.assertRaises(ValueError):
            await read_packet(reader)

    async def test_relay_rejects_arbitrary_destination_ports(self):
        reader = asyncio.StreamReader()
        reader.feed_data(struct.pack('!IHH', 1, 22, 0))
        with self.assertRaises(ValueError):
            await read_relay_frame(reader)
        with self.assertRaises(ValueError):
            relay_frame(1, 443, b'no arbitrary network access')

    async def test_relay_carries_binary_datagrams_in_both_directions(self):
        class Echo(asyncio.DatagramProtocol):
            def connection_made(self, transport):self.transport = transport
            def datagram_received(self, data, peer):self.transport.sendto(data, peer)
        loop = asyncio.get_running_loop()
        echo = None
        for port in reversed(range(10000, 10020)):
            try:
                echo, _ = await loop.create_datagram_endpoint(Echo, local_addr=('127.0.0.1', port))
                break
            except OSError:continue
        if echo is None:self.skipTest('All test RTP ports are already occupied')
        process = await asyncio.create_subprocess_exec(sys.executable,
            str(ROOT / 'server/telephony/colima_udp.py'), 'server',
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        try:
            self.assertEqual(await asyncio.wait_for(process.stdout.readexactly(len(MAGIC)), 3), MAGIC)
            audio = bytes(range(256)) * 2
            process.stdin.write(relay_frame(7, port, audio))
            await process.stdin.drain()
            self.assertEqual(await asyncio.wait_for(read_relay_frame(process.stdout), 3), (7, 0, audio))
        finally:
            echo.close()
            process.stdin.close()
            await process.stdin.wait_closed()
            await asyncio.wait_for(process.wait(), 3)
        self.assertEqual(process.returncode, 0)

    async def asyncSetUp(self):
        self.api = FakeAPI()
        self.phone = PhoneServer(Settings(), self.api, FakeRecognizer())
        self.server = await asyncio.start_server(self.phone.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.connections = []

    async def asyncTearDown(self):
        self.api.release.set()
        for _, writer in self.connections:
            writer.close()
            await writer.wait_closed()
        for _ in range(100):
            if not self.phone.active:
                break
            await asyncio.sleep(.01)
        self.server.close()
        await self.server.wait_closed()

    async def connect(self):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        self.connections.append((reader, writer))
        writer.write(packet(1, uuid.uuid4().bytes))
        await writer.drain()
        return reader, writer

    async def receive_reply(self, reader):
        kind, _ = await asyncio.wait_for(read_packet(reader), 3)
        self.assertEqual(kind, 0x10)
        await asyncio.sleep(.36)  # Output pacing and half-duplex echo guard.

    async def voice_turn(self, writer):
        writer.write(b"".join(packet(0x10, VOICE) for _ in range(12)))
        writer.write(b"".join(packet(0x10, QUIET) for _ in range(36)))
        await writer.drain()

    async def test_voice_keypad_and_hangup_close_the_same_session(self):
        reader, writer = await self.connect()
        await self.receive_reply(reader)
        await self.voice_turn(writer)
        await self.receive_reply(reader)
        for digit in "999*9876543210#":
            writer.write(packet(3, digit.encode()))
        await writer.drain()
        await self.receive_reply(reader)
        writer.write(packet(0))
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
        self.assertEqual(self.api.answers, ["Book a doctor appointment", "9876543210"])
        starts = [sid for event, sid in self.api.events if event == "start"]
        ends = [sid for event, sid in self.api.events if event == "end"]
        self.assertEqual(starts, ends)
        self.assertTrue(starts[0].startswith("sip-"))

    async def test_second_call_does_not_share_first_call_state(self):
        reader, _ = await self.connect()
        await self.receive_reply(reader)
        other, writer = await asyncio.open_connection("127.0.0.1", self.port)
        self.connections.append((other, writer))
        self.assertEqual(await asyncio.wait_for(other.read(), 1), b"")
        self.assertEqual(sum(event == "start" for event, _ in self.api.events), 1)

    async def test_hangup_waits_for_pending_mutation_before_cleanup(self):
        self.api.block_ask = True
        reader, writer = await self.connect()
        await self.receive_reply(reader)
        await self.voice_turn(writer)
        for _ in range(100):
            if self.api.ask_started.is_set():
                break
            await asyncio.sleep(.01)
        self.assertTrue(self.api.ask_started.is_set())
        writer.write(packet(0))
        await writer.drain()
        await asyncio.sleep(.03)
        self.assertNotIn("end", [event for event, _ in self.api.events])
        self.api.release.set()
        await asyncio.wait_for(reader.read(), 2)
        self.assertEqual([event for event, _ in self.api.events], ["start", "ask-finished", "end"])

    async def test_malformed_handshake_does_not_start_a_booking_session(self):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        self.connections.append((reader, writer))
        writer.write(packet(0x10, VOICE))
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
        self.assertEqual(self.api.events, [])

    async def test_transfer_publishes_audio_then_returns_normally_to_asterisk(self):
        with tempfile.TemporaryDirectory() as directory:
            self.phone.settings=Settings(transfer_dir=directory)
            outcomes=[]
            self.api.transfer_outcome=lambda *args:outcomes.append(args)
            self.api.ask=lambda *_:dict(reply='Connecting reception.',transfer=dict(reference='H-1',summary='Doctor appointment.'))
            reader,writer=await self.connect()
            await self.receive_reply(reader)
            await self.voice_turn(writer)
            await self.receive_reply(reader)
            self.assertEqual(await asyncio.wait_for(read_packet(reader),3),(0,b''))
            self.assertEqual(await asyncio.wait_for(reader.read(),3),b'')
            markers=list(Path(directory).glob('*.json'))
            self.assertEqual(len(markers),1)
            payload=json.loads(markers[0].read_text())
            self.assertEqual(set(payload),{'session','reference'})
            self.assertEqual(payload['reference'],'H-1')
            self.assertEqual(outcomes,[(payload['session'],'H-1','Ringing')])
            for suffix in ('-summary.wav','-unavailable.wav'):
                with wave.open(str(Path(directory)/(markers[0].stem+suffix))) as audio:
                    self.assertEqual(audio.getframerate(),8000)
                    self.assertGreater(audio.getnframes(),0)

    async def test_transfer_audio_failure_keeps_caller_with_ai(self):
        with tempfile.TemporaryDirectory() as directory:
            self.phone.settings=Settings(transfer_dir=directory)
            outcomes=[]
            self.api.transfer_outcome=lambda *args:outcomes.append(args)
            self.api.ask=lambda *_:dict(reply='Connecting.',transfer=dict(reference='H-2',summary='Bad summary audio'))
            self.api.speech=lambda text: b'' if text=='Bad summary audio' else QUIET
            reader,writer=await self.connect()
            await self.receive_reply(reader)
            await self.voice_turn(writer)
            await self.receive_reply(reader)
            self.assertEqual(outcomes[0][1:],('H-2','Failed'))
            self.assertEqual(list(Path(directory).iterdir()),[])
            self.assertTrue(self.phone.active)
            writer.write(packet(0));await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.read(),3),b'')


class CarePlusContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.environment = patch.dict(os.environ, VANI_STORAGE="sqlite", VANI_DB=cls.temp.name + "/demo.sqlite")
        cls.environment.start()
        sys.path.insert(0, str(ROOT / "server/voice"))
        # Keep tests offline and avoid loading the large Kokoro model. All real
        # HTTP handlers, booking transactions and staff records still execute.
        with patch("kokoro_onnx.Kokoro"):
            cls.app = importlib.import_module("careplus_app")
        cls.app.Handler.log_message = lambda *_: None
        cls.http = cls.app.ThreadingHTTPServer(("127.0.0.1", 0), cls.app.Handler)
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.thread.start()
        cls.client = CarePlusClient(f"http://127.0.0.1:{cls.http.server_port}", "en")

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.thread.join()
        cls.environment.stop()
        cls.temp.cleanup()

    def test_telephone_booking_has_no_sms_or_checkout_side_effects(self):
        session = "sip-contract-test"
        self.client.start(session)
        with patch.object(self.app.delivery, "send") as sms, \
             patch.object(self.app.desk.checkout, "prepare") as checkout, \
             patch.object(self.app.desk.payment_email, "offer") as email:
            for text in ("Book appointment with Sharma", "yes", "Demo Caller", "9876543210"):
                result = self.client.ask(session, text)
            self.assertEqual(result["step"], "otp")
            self.assertFalse(result["smsEnabled"])
            self.assertIn("otp", result)
            self.client.ask(session, result["otp"])
            booked = self.client.ask(session, "confirm")
            self.assertIn("booking", booked)
            self.assertNotIn("deposit", booked)
            self.assertIn("Payment is at reception", telephone_reply(booked, "en"))
            self.client.ask(session, "email payment link")
            self.client.ask(session, "send real SMS")
            sms.assert_not_called()
            checkout.assert_not_called()
            email.assert_not_called()
        self.client.end(session)
        with self.app.care.connect() as connection:
            call = connection.select("desk_calls", ["ended"], {"token": self.app.desk.token(session)}).fetchone()
            self.assertIsNotNone(call[0])
            self.assertFalse(connection.select("booking_calls", ["session"], {"session": session}).fetchone())
            # Confirmed appointment survives hangup.
            self.assertIsNotNone(self.app.services.existing(connection, booked["booking"]))

    def test_api_advertises_safe_telephone_channel(self):
        capability = self.client.request('/api/telephony')
        self.assertEqual(capability['channel'], 'sip-demo')
        self.assertIs(capability['sms'], False)
        self.assertIs(capability['payments'], False)

    def test_live_transfer_http_contract_and_staff_summary(self):
        client=CarePlusClient(self.client.base_url,'en',transfer=True)
        session='sip-transfer-contract'
        client.start(session)
        for text in ('Book appointment with Sharma','yes','Example Patient','9876543210'):
            draft=client.ask(session,text)
        result=client.ask(session,'connect me to reception')
        self.assertIn('transfer',result)
        self.assertNotIn(draft['otp'],result['transfer']['summary'])
        client.transfer_outcome(session,result['handoff'],'Ringing')
        client.transfer_outcome(session,result['handoff'],'No answer')
        report=client.request('/api/desk')['console']
        ticket=next(h for h in report['handoffs'] if 'H-'+str(h['id'])==result['handoff'])
        self.assertEqual(ticket['transfer'],'No answer')
        self.assertIn('Example Patient',ticket['summary'])
        client.end(session)


if __name__ == "__main__":
    unittest.main()
