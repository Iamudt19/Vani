import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server/voice'))
import desk, booking, care, checkout, delivery, public_booking


class PublicBookingTest(unittest.TestCase):
    def test_public_bed_to_verified_payment_link(self):
        session = str(uuid4())
        def ask(text):
            return public_booking.answer(session, text, '', 'en')
        with tempfile.TemporaryDirectory() as tmp, patch.object(care, 'db', Path(tmp)/'test.sqlite'), patch.dict(os.environ, {
            'VANI_STORAGE':'sqlite', 'RENDER':'true', 'TWILIO_VERIFY_SERVICE_SID':'',
            'TWILIO_ACCOUNT_SID':'fixture', 'TWILIO_AUTH_TOKEN':'fixture', 'TWILIO_PHONE_NUMBER':'fixture',
            'RAZORPAY_KEY_ID':'rzp_test_fixture', 'RAZORPAY_KEY_SECRET':'fixture'
        }), patch.object(delivery, 'send') as sms, patch.object(checkout, 'client') as api:
            care.setup()
            booking.setup()
            desk.setup()
            self.assertEqual(ask('Book one bit for me')['step'], 'type')
            self.assertIn('rupees', ask('General')['reply'])
            for question, step in [('tomorrow at 10 am','days'),('two days','name'),('Test Patient','age'),('35','mobile')]:
                self.assertEqual(ask(question)['step'], step)
            challenge = ask('9876543210')
            self.assertNotIn('otp', challenge)
            self.assertEqual(challenge['step'],'otp')
            code = re.search(r'code: (\d{6})', sms.call_args.args[1])[1]
            self.assertEqual(ask('000000')['step'], 'otp')
            self.assertEqual(ask(code)['step'], 'confirm')
            confirmed = ask('confirm')
            self.assertEqual(confirmed['step'], 'payment-choice')
            self.assertEqual(ask('email link')['step'], 'email')
            self.assertEqual(ask('test@example.org')['step'], 'email-confirm')
            links = api.return_value.payment_link
            links.create.return_value = {'id':'plink_test', 'short_url':'https://rzp.io/example'}
            links.fetch.return_value = {'customer':{'email':'test@example.org'}}
            sent = ask('yes')
            self.assertEqual(sent['link'], 'https://rzp.io/example')
            links.notifyBy.assert_called_once_with('plink_test','email',timeout=8)
            self.assertEqual(links.create.call_args.args[0]['amount'],50000)
            with care.connect() as c:
                self.assertEqual(c.select('bookings',['status'],{'id':confirmed['booking']}).fetchone()[0], 'Reserved')
                self.assertEqual(checkout.get(c,confirmed['booking'],desk.token(public_booking.owner(session)))['state'],'Pending')


if __name__ == '__main__':
    unittest.main()
