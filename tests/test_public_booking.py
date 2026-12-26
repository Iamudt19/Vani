"""Signed public booking compatibility and explicit durable payment delivery."""
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'server'/'voice'))
import booking
import care
import checkout
import delivery
import desk
import durable_jobs
import notifications
import public_api
import public_booking
import language


class PublicBookingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(care, 'db', Path(self.tmp.name)/'test.sqlite')
        self.env_patch = patch.dict(os.environ, {
            'VANI_STORAGE': 'sqlite', 'RENDER': 'true', 'VANI_PUBLIC_WORKFLOW': 'booking',
            'VANI_DEMO_MODE': 'false', 'VANI_SESSION_SECRET': 'isolated-public-booking-test-secret-123456',
            'TWILIO_VERIFY_SERVICE_SID': '', 'TWILIO_ACCOUNT_SID': 'fixture',
            'TWILIO_AUTH_TOKEN': 'fixture', 'TWILIO_PHONE_NUMBER': 'fixture',
            'RAZORPAY_MODE': 'test', 'RAZORPAY_KEY_ID': 'rzp_test_fixture',
            'RAZORPAY_KEY_SECRET': 'fixture', 'GMAIL_ADDRESS': 'sender@example.org',
            'GMAIL_APP_PASSWORD': 'fixture'})
        self.db_patch.start()
        self.env_patch.start()
        care.setup()
        booking.setup()
        desk.setup()
        self.session = public_api.new_session()['session']

    def tearDown(self):
        self.env_patch.stop()
        self.db_patch.stop()
        self.tmp.cleanup()

    def ask(self, text):
        return public_booking.answer(self.session, text, '', 'en')

    def test_unsigned_and_tampered_sessions_cannot_book(self):
        for session in (str(uuid4()), self.session[:-1]+'X', ''):
            self.assertIsNone(public_booking.owner(session))
            result = public_booking.answer(session, 'book a bed', '', 'en')
            self.assertNotIn('booking', result)
            self.assertIn('private session', result['reply'])
        with care.connect(readonly=True) as c:
            self.assertEqual(c.select('booking_calls', ['count(*)']).fetchone()[0], 0)

    def test_public_information_policy_blocks_private_topics_before_data_access(self):
        questions = ('appointments', 'patients', 'lab bookings', 'lab appointments',
                     'lab tests booked', 'future reservations', 'upcoming confirmed bookings')
        with care.connect(readonly=True) as connection:
            with patch.object(connection, 'select', wraps=connection.select) as select:
                for question in questions:
                    with self.subTest(question=question):
                        reply = care.answer(question, public=True, connection=connection)['reply']
                        self.assertIn('reception', reply)
                        self.assertNotRegex(reply, r'\b(?:A\d+|VAN-\d+|LAB-\d+)\b')
                self.assertFalse({'appointments', 'patients', 'labs', 'bookings'} &
                                 {call.args[0] for call in select.call_args_list})
        # Staff information behavior remains unchanged by the public policy.
        self.assertIn('A01', care.answer('appointments')['reply'])

    def test_previous_topic_and_classifier_cannot_bypass_public_information_policy(self):
        for question, previous in (('which ones', 'appointments'), ('what about tomorrow', 'patients')):
            with self.subTest(question=question, previous=previous):
                self.assertIn('reception', care.answer(question, previous, public=True)['reply'])
        for topic in ('appointments', 'patients'):
            with self.subTest(classified_topic=topic), patch.object(care, 'lookup', return_value=topic):
                self.assertIn('reception', care.answer('existing consultations', public=True)['reply'])

    def test_public_fallback_without_sms_credentials_hides_private_information(self):
        with patch.dict(os.environ, {'TWILIO_ACCOUNT_SID':'', 'TWILIO_AUTH_TOKEN':'',
                                     'TWILIO_PHONE_NUMBER':'', 'TWILIO_VERIFY_SERVICE_SID':''}):
            for question in ('appointments', 'patients', 'lab bookings'):
                with self.subTest(question=question):
                    self.assertIn('reception', self.ask(question)['reply'])
            self.assertIn('reception', public_api.answer(self.session, 'what about tomorrow', 'patients')['reply'])

    def test_public_booking_information_paths_apply_the_same_data_policy(self):
        for flags in ({'readonly':True}, {'public':True}):
            with self.subTest(flags=flags):
                result = booking.turn(self.session, 'How many appointments?', '', **flags)
                self.assertIn('reception', result['reply'])
        self.assertIn('Sharma', care.answer('Is a cardiologist available on Monday?', public=True)['reply'])

    def test_all_bed_rates_come_from_the_same_readonly_directory_query(self):
        with patch.dict(os.environ, {'TWILIO_ACCOUNT_SID':'', 'TWILIO_AUTH_TOKEN':''}):
            result = self.ask('What are the bed rates?')
        for expected in ('General 1000', 'Private 3000', 'ICU 5000', 'Emergency 2000'):
            self.assertIn(expected,result['reply'])
        with care.connect(readonly=True) as connection:
            self.assertEqual(connection.select('booking_calls',['count(*)']).fetchone()[0],0)

    def test_public_bed_to_verified_payment_link(self):
        with patch.object(delivery, 'send', return_value='SMfixture') as sms, \
                patch.object(checkout, 'client') as api, patch('payment_email.transmit') as smtp:
            self.assertEqual(self.ask('Book one bit for me')['step'], 'type')
            self.assertIn('rupees', self.ask('General')['reply'])
            for question, step in [('tomorrow at 10 am', 'days'), ('two days', 'name'),
                                   ('Test Patient', 'age'), ('35', 'mobile')]:
                self.assertEqual(self.ask(question)['step'], step)
            challenge = self.ask('9876543210')
            self.assertNotIn('otp', challenge)
            self.assertEqual(challenge['step'], 'otp')
            code = re.search(r'code: (\d{6})', sms.call_args.args[1])[1]
            self.assertEqual(self.ask('000000')['step'], 'otp')
            self.assertEqual(self.ask(code)['step'], 'confirm')
            confirmed = self.ask('confirm')
            reference = confirmed['booking']
            owner = desk.token(public_booking.owner(self.session))
            self.assertIn('unpaid', confirmed['reply'].lower())
            api.return_value.payment_link.create.assert_not_called()
            smtp.assert_not_called()

            links = api.return_value.payment_link
            links.create.return_value = {'id': 'plink_test', 'short_url': 'https://rzp.io/example'}
            hosted = checkout.request(owner, dict(action='link', reference=reference))
            self.assertEqual(hosted['link'], 'https://rzp.io/example')
            self.assertEqual(links.create.call_args.args[0]['amount'], 50000)
            self.assertEqual(links.create.call_args.args[0]['notify'], {'sms': False, 'email': False})
            links.notifyBy.assert_not_called()
            smtp.assert_not_called()

            def consented_delivery(c):
                return notifications.queue_link(c, reference, owner, 'Email', 'test@example.org')
            job = care.transact(consented_delivery, guards=[])
            self.assertEqual(job, care.transact(consented_delivery, guards=[]))
            smtp.assert_not_called()  # queued does not claim that a message was sent
            links.notifyBy.assert_not_called()
            self.assertTrue(durable_jobs.run_specific(job))
            self.assertFalse(durable_jobs.run_specific(job))
            self.assertEqual(smtp.call_count, 1)
            self.assertIn(hosted['link'], smtp.call_args.args[0].get_content())
            self.assertEqual(smtp.call_args.args[0]['To'], 'test@example.org')

            other = public_api.new_session()['session']
            with self.assertRaises(ValueError):
                checkout.request(desk.token(other), dict(action='status', reference=reference))
            with care.connect(readonly=True) as c:
                self.assertEqual(c.select('bookings', ['status'], {'id': reference}).fetchone()[0], 'Reserved')
                payment = checkout.get(c, reference, owner)
                self.assertEqual(payment['state'], 'Pending')
                self.assertEqual(payment['booking_state'], 'awaiting_payment')
                self.assertFalse(checkout.status(payment)['paid'])

    def test_complete_spoken_bed_otp_email_and_payment_link_conversation(self):
        with patch.object(delivery, 'send', return_value='SMfixture') as sms, \
                patch.object(checkout, 'client') as api, patch('payment_email.transmit') as smtp:
            api.return_value.payment_link.create.return_value = {
                'id':'plink_spoken', 'short_url':'https://rzp.io/spoken-fixture'}
            for question,step in [('book a general bed','arrival'),('tomorrow','arrival'),
                                  ('10 am','days'),('I will need it for two days','name'),
                                  ('Example Patient','age'),('my age is thirty five','mobile')]:
                with self.subTest(question=question):
                    self.assertEqual(self.ask(question)['step'],step)
            challenge = self.ask('my number is +91 98765 43210')
            self.assertEqual(challenge['step'],'otp')
            self.assertEqual(challenge['mobileSuffix'],'3210')
            self.assertNotIn('otp',challenge)
            code = re.search(r'code: (\d{6})',sms.call_args.args[1])[1]
            self.assertTrue(self.ask(code)['verified'])
            confirmed = self.ask('yes confirm it')
            self.assertEqual(confirmed['step'],'payment-choice')
            self.assertIn('unpaid',confirmed['reply'])
            smtp.assert_not_called()
            api.return_value.payment_link.create.assert_not_called()
            self.assertEqual(self.ask('Can you send it by email?')['step'],'email')
            address = self.ask('my email is fictional@example.org')
            self.assertEqual(address['step'],'email-confirm')
            self.assertEqual(address['emailPreview'],'fictional@example.org')
            smtp.assert_not_called()
            sent = self.ask('yes')
            self.assertEqual(sent['link'],'https://rzp.io/spoken-fixture')
            self.assertEqual(sent['linkReference'],confirmed['booking'])
            self.assertEqual(sent['deliveryState'],'sent')
            self.assertEqual(smtp.call_count,1)
            self.assertEqual(smtp.call_args.args[0]['To'],'fictional@example.org')
            self.assertEqual(sms.call_count,1)
            with care.connect(readonly=True) as connection:
                saved = checkout.get(connection,confirmed['booking'],desk.token(self.session))
                self.assertEqual(saved['state'],'Pending')
                self.assertFalse(checkout.status(saved)['paid'])

    def test_spoken_quantities_preserve_limits_and_reject_decimal_coercion(self):
        self.assertEqual(language.number(language.normalize('मेरी उम्र पैंतीस है','age')),35)
        self.assertIsNone(booking.parse_arrival('yesterday at 10 am','2099-01-01'))
        for value,expected in [('my age is thirty five',35),('I am 35 years',35),
                               ('age is one hundred and twenty',120),('35.5',None),
                               ('twenty cats',None),('-5',None)]:
            with self.subTest(age=value):
                self.assertEqual(booking.quantity(value.lower(),'age'),expected)
        for value,expected in [('I will need it for two days',2),('for twenty one nights',21),
                               ('two and three days',None),('2.5 days',None)]:
            with self.subTest(days=value):
                self.assertEqual(booking.quantity(value.lower(),'days'),expected)


if __name__ == '__main__':
    unittest.main()
