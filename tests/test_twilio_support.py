import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server/voice'))
import booking
import care
import delivery
import desk
import public_api
import twilio_support


class TwilioSupportTest(unittest.TestCase):
    def test_phone_formats_and_errors(self):
        self.assertEqual(twilio_support.call_number('98765 43210'), '+919876543210')
        self.assertEqual(twilio_support.call_number('+1 202 555 0123'), '+12025550123')
        self.assertIsNone(twilio_support.call_number('123'))
        self.assertIn('Verify', twilio_support.error_message(21608))
        self.assertIn('Geo Permissions', twilio_support.error_message(60605))
        self.assertIn('60203', twilio_support.error_message(60203))

    def test_async_sms_failure_is_reported_on_next_turn(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                'VANI_STORAGE':'sqlite', 'TWILIO_AUTH_TOKEN':'test-token',
                'TWILIO_VERIFY_SERVICE_SID':''}), patch.object(care, 'db', Path(tmp)/'test.sqlite'):
            care.setup(); booking.setup(); desk.setup()
            sid, nonce = 'test-call', 'test-code'
            state = dict(step='otp', service='Doctor', mobile='9876543210', code=delivery.digest(sid, nonce))
            with care.connect() as c:
                c.insert('booking_calls', dict(session=sid, state=json.dumps(state), expires=booking.stamp()+600))
            class Rejected(Exception):
                code=21608
            with patch('delivery.send', side_effect=Rejected()), patch('threading.Thread') as thread:
                delivery.notify(sid, dict(step='otp', otp=nonce, reply=''), 'en', async_send=True)
                thread.call_args.kwargs['target']()
            reply=public_api._answer(sid, 'hello')
            self.assertEqual(reply['step'], 'mobile')
            self.assertIn('21608', reply['reply'])
