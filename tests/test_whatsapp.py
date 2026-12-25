"""Offline webhook, replay protection and shared booking/payment isolation."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server/voice'))
import whatsapp_bot as wa


def event(text='hello', key='wamid.test', sender='919876543210', phone='123', at=None):
    return dict(object='whatsapp_business_account', entry=[dict(changes=[dict(value=dict(
        metadata=dict(phone_number_id=phone), messages=[dict(id=key, type='text',
        timestamp=str(int(time.time()) if at is None else at),
        **{'from': sender}, text=dict(body=text))]))])])


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.inbox = wa.Inbox(Path(self.temp.name) / 'inbox.sqlite')
        self.env = patch.dict(os.environ, dict(WHATSAPP_APP_SECRET='test-secret',
            WHATSAPP_VERIFY_TOKEN='test-verify', WHATSAPP_ACCESS_TOKEN='test-access',
            WHATSAPP_PHONE_NUMBER_ID='123', WHATSAPP_GRAPH_VERSION='v25.0'))
        self.env.start()
        self.cloud = wa.Cloud()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_signature_and_raw_body(self):
        body = b'{"entry":[]}'
        signature = 'sha256=' + hmac.new(b'test-secret', body, hashlib.sha256).hexdigest()
        self.assertTrue(self.cloud.authentic(body, signature))
        self.assertFalse(self.cloud.authentic(body + b' ', signature))
        self.assertFalse(self.cloud.authentic(body, ''))

    def test_dedupe_recipient_and_window(self):
        self.inbox.accept(event(), '123')
        self.inbox.accept(event(), '123')
        self.inbox.accept(event(key='wrong', phone='456'), '123')
        self.inbox.accept(event(key='old', at=int(time.time()) - 86400), '123')
        with self.inbox.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0], 1)

    def test_duplicate_cannot_repeat_booking_or_send(self):
        bot = Mock(); bot.answer.return_value = 'A reply'
        self.cloud.send = Mock(return_value='outbound-id')
        self.inbox.accept(event(), '123')
        self.assertTrue(wa.process_one(self.inbox, self.cloud, bot))
        self.inbox.accept(event(), '123')
        self.assertFalse(wa.process_one(self.inbox, self.cloud, bot))
        bot.answer.assert_called_once()
        self.cloud.send.assert_called_once_with('919876543210', 'A reply')

    def test_ambiguous_send_is_not_replayed(self):
        self.inbox.accept(event(), '123')
        self.cloud.send = Mock(side_effect=TimeoutError())
        bot = Mock(); bot.answer.return_value = 'Booked'
        wa.process_one(self.inbox, self.cloud, bot)
        self.assertFalse(wa.process_one(self.inbox, self.cloud, bot))
        with self.inbox.connect() as db:
            self.assertEqual(db.execute('SELECT state FROM inbox').fetchone()[0], 'review')

    def test_crash_and_ready_recovery(self):
        self.inbox.accept(event(), '123')
        self.inbox.update('wamid.test', 'working')
        restarted = wa.Inbox(self.inbox.path)
        self.assertIsNone(restarted.next())
        restarted.accept(event(key='safe'), '123')
        restarted.update('safe', 'ready', reply='Saved reply')
        bot = Mock(); self.cloud.send = Mock(return_value='sent')
        wa.process_one(restarted, self.cloud, bot)
        bot.answer.assert_not_called()
        self.cloud.send.assert_called_once_with('919876543210', 'Saved reply')

    def test_worker_rechecks_window(self):
        now = int(time.time())
        self.inbox.accept(event(at=now), '123')
        bot = Mock(); self.cloud.send = Mock()
        wa.process_one(self.inbox, self.cloud, bot, now=now + 86400)
        bot.answer.assert_not_called(); self.cloud.send.assert_not_called()

    def test_http_verification_and_signed_ingestion(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), wa.handler(self.cloud, self.inbox))
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        def request(method, path, body=None, headers=None):
            client = HTTPConnection(*server.server_address, timeout=3)
            try:
                client.request(method, path, body, headers or {})
                response = client.getresponse()
                return response.status, response.read()
            finally:
                client.close()
        try:
            self.assertEqual(request('GET', '/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=test-verify&hub.challenge=abc'), (200, b'abc'))
            self.assertEqual(request('GET', '/webhooks/whatsapp?hub.verify_token=wrong')[0], 403)
            body = json.dumps(event()).encode()
            self.assertEqual(request('POST', '/webhooks/whatsapp', body)[0], 403)
            signature = 'sha256=' + hmac.new(b'test-secret', body, hashlib.sha256).hexdigest()
            self.assertEqual(request('POST', '/webhooks/whatsapp', body,
                {'X-Hub-Signature-256': signature})[0], 200)
            self.assertIsNotNone(self.inbox.next())
            self.assertEqual(request('GET', '/api/records')[0], 404)
        finally:
            server.shutdown(); server.server_close(); thread.join()


class BookingTests(unittest.TestCase):
    def test_text_booking_and_payment_sender_isolation(self):
        import care, checkout
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'VANI_STORAGE': 'sqlite'}), patch.object(care, 'db', Path(directory) / 'care.sqlite'):
            bot = wa.Bot('test-secret')
            sender = '919876543210'
            for text in ('Book appointment with Sharma', 'yes', 'Example Caller', '9876543210'):
                reply = bot.answer(sender, text)
            self.assertIn('DEMO code:', reply)
            import re
            code = re.search(r'DEMO code: (\d+)', reply)[1]
            bot.answer(sender, code)
            reply = bot.answer(sender, 'confirm')
            self.assertIn('payment link', reply)
            with patch.object(checkout, 'enabled', return_value=True), patch.object(checkout, 'deliver_link') as deliver:
                deliver.side_effect = lambda owner, ref, send: send(500, 'https://rzp.io/test')
                self.assertIn('https://rzp.io/test', bot.answer(sender, 'payment link'))
                self.assertIn('confirm a booking', bot.answer('919876543211', 'payment link'))
                deliver.assert_called_once()


if __name__ == '__main__':
    unittest.main()
