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
    def test_spoken_month_dates_and_morning_times(self):
        import datetime as dt
        fixed = dt.datetime(2026, 12, 28, 8, tzinfo=care.now().tzinfo)
        with patch.object(care, 'now', return_value=fixed):
            for phrase in ('1 st jan at 10 am', '1 st january at 10 am',
                           'January 1st at 10 a.m.', '1st of January 2027 at 10 AM'):
                with self.subTest(phrase=phrase):
                    arrival = booking.parse_arrival(phrase)
                    self.assertEqual(dt.datetime.fromtimestamp(arrival, fixed.tzinfo),
                                     fixed.replace(year=2027, month=1, day=1, hour=10))
            for phrase in ('tommrow morning 10', 'tomorrow morning at 10',
                           'tomorrow morning 10:30'):
                with self.subTest(phrase=phrase):
                    arrival = booking.parse_arrival(phrase)
                    self.assertEqual(dt.datetime.fromtimestamp(arrival, fixed.tzinfo),
                                     fixed.replace(day=29, hour=10, minute=30 if ':30' in phrase else 0))
            for phrase in ('31st February at 10 am', '1st January 2026 at 10 am',
                           '1st January at 13 pm', '1st January', 'tomorrow at 10'):
                with self.subTest(invalid=phrase):
                    self.assertIsNone(booking.parse_arrival(phrase))
            self.assertIsNone(booking.parse_arrival('31 February at 10 am', '2027-01-01'))
            slots = booking._extract_bed_slots('tommrow morning 10 ,5 days ,aman ,9876543210')
            self.assertEqual(slots['arrival'], int(fixed.replace(day=29, hour=10).timestamp()))
            self.assertEqual(slots['days'], 5)
            self.assertEqual(slots['mobile'], '9876543210')

    def test_date_only_then_time_and_days_remembers_named_date(self):
        import datetime as dt
        import json
        fixed = dt.datetime(2026, 12, 28, 8, tzinfo=care.now().tzinfo)
        with patch.object(care, 'now', return_value=fixed):
            booking.turn('split-date', 'book icu bed', '', readonly=True)
            booking.turn('split-date', '1 st january', '', readonly=True)
            result = booking.turn('split-date', '10 am for 5 days', '', readonly=True)
            self.assertEqual(result['step'], 'name')
            with care.connect(readonly=True) as c:
                state = json.loads(c.select('booking_calls', ['state'], {'session': 'split-date'}).fetchone()[0])
            self.assertEqual(booking.display(state['arrival']), '01 Jan 2027 10:00 AM')
            self.assertEqual(state['days'], 5)

    def test_grouped_bed_intake_accepts_named_date_and_retains_details(self):
        import datetime as dt
        import json
        fixed = dt.datetime(2026, 12, 28, 8, tzinfo=care.now().tzinfo)
        with patch.object(care, 'now', return_value=fixed):
            booking.turn('spoken-date', 'book icu bed', '', readonly=True)
            partial = booking.turn('spoken-date', '5 days my number is 9876543210', '', readonly=True)
            self.assertNotIn("I didn't catch", partial['reply'])
            result = booking.turn('spoken-date', '1 st january at 10 am', '', readonly=True)
            self.assertEqual(result['step'], 'name')
            self.assertNotIn('Please share the arrival', result['reply'])
            with care.connect(readonly=True) as c:
                state = json.loads(c.select('booking_calls', ['state'], {'session': 'spoken-date'}).fetchone()[0])
            self.assertEqual(state['days'], 5)
            self.assertEqual(state['mobile'], '9876543210')
            self.assertEqual(booking.display(state['arrival']), '01 Jan 2027 10:00 AM')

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

    def test_online_bed_hold_survives_end_and_expires(self):
        with patch.object(delivery,'send') as sms, patch.object(checkout,'client') as api:
            for q in ['book a general bed','tomorrow at 10 am','two days','Test Patient','35','9876543210']:
                self.ask(q)
            code=re.search(r'code: (\d{6})',sms.call_args.args[1])[1]
            for q in [code,'confirm','test@example.org','yes']:
                self.ask(q)
            api.return_value.payment_link.create.return_value={'id':'plink_test','short_url':'https://rzp.io/example'}
            ref=self.ask('pay online')['linkReference']
            booking.end(self.session)
            with care.connect() as c:
                self.assertEqual(c.select('bookings',['status'],{'id':ref}).fetchone()[0],'Awaiting payment')
                c.update('desk_payments',{'hold_until':1},{'reference':ref})
            self.assertTrue(checkout.expire_hold(ref))
            with care.connect(readonly=True) as c:
                self.assertEqual(c.select('bookings',['status'],{'id':ref}).fetchone()[0],'Expired')

    def test_online_appointment_requires_capture(self):
        # Keep the next offered appointment outside the payment cutoff at any test time.
        with care.connect() as c:
            tomorrow = str((care.now().weekday() + 1) % 7)
            c.update('doctors', {'weekdays': tomorrow}, {'id': 'D01'})
        with patch.object(delivery,'send',return_value='SMfixture') as sms, patch.object(checkout,'client') as api, patch('payment_email.configured',return_value=True), patch('payment_email.transmit') as mail:
            for text,step in [('Book appointment with Sharma','time'),('yes','name'),('Test Patient','mobile'),('9876543210','otp')]:
                self.assertEqual(self.ask(text)['step'],step)
            code=re.search(r'code: (\d{6})',sms.call_args.args[1])[1]
            for text,step in [(code,'confirm'),('confirm','email'),('test at example dot org','email-confirm'),('yes','checkout')]:
                self.assertEqual(self.ask(text)['step'],step)
            links=api.return_value.payment_link
            links.create.return_value={'id':'plink_test','short_url':'https://rzp.io/example'}
            result=self.ask('pay online')
            ref=result['linkReference']
            self.assertNotIn('booking',result)
            self.assertEqual(result['deliveryState'],'queued')
            self.assertNotIn('link',result)
            durable_jobs.run_once()
            links.fetch.return_value=dict(links.create.call_args.args[0],id='plink_test',status='created')
            durable_jobs.run_once()
            self.assertEqual(mail.call_count,1)
            self.assertIn('https://rzp.io/example',mail.call_args.args[0].get_content())
            with care.connect(readonly=True) as c:
                self.assertEqual(c.select('appointments',['status'],{'id':ref}).fetchone()[0],'Awaiting payment')
            links.fetch.return_value.update(status='paid',amount_paid=50000,payments=[{'payment_id':'pay_test'}])
            api.return_value.payment.fetch.return_value=dict(id='pay_test',amount=50000,currency='INR',status='captured',captured=True)
            for _ in range(2):
                self.assertEqual(self.ask('check payment status')['paidReference'],ref)
                durable_jobs.run_once()
            self.assertEqual(mail.call_count,2)
            self.assertIn('Status: confirmed',mail.call_args.args[0].get_content())
            with care.connect(readonly=True) as c:
                self.assertEqual(c.select('appointments',['status'],{'id':ref}).fetchone()[0],'Confirmed')

    def test_public_bed_to_verified_payment_link(self):
        with patch.object(delivery, 'send', return_value='SMfixture') as sms, \
                patch.object(checkout, 'client') as api, patch('payment_email.configured',return_value=True), patch('payment_email.transmit') as smtp:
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
            self.assertEqual(self.ask('confirm')['step'],'email')
            self.assertEqual(self.ask('invalid')['step'],'email')
            self.assertEqual(self.ask('test@example.org')['step'],'email-confirm')
            self.assertEqual(self.ask('yes')['step'],'checkout')
            confirmed = self.ask('pay at reception')
            reference = confirmed['booking']
            owner = desk.token(public_booking.owner(self.session))
            self.assertIn('due at reception', confirmed['reply'].lower())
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
                patch.object(checkout, 'client') as api, patch('payment_email.configured',return_value=True), \
                patch('payment_email.transmit') as smtp:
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
            self.assertEqual(confirmed['step'],'email')
            smtp.assert_not_called()
            api.return_value.payment_link.create.assert_not_called()
            self.assertEqual(self.ask('Can you send it by email?')['step'],'email')
            address = self.ask('my email is fictional@example.org')
            self.assertEqual(address['step'],'email-confirm')
            self.assertEqual(address['emailPreview'],'fictional@example.org')
            smtp.assert_not_called()
            sent = self.ask('yes')
            self.assertEqual(sent['step'],'checkout')
            sent = self.ask('pay online')
            durable_jobs.run_once()
            self.assertNotIn('link',sent)
            self.assertIn('https://rzp.io/spoken-fixture',smtp.call_args.args[0].get_content())
            self.assertEqual(sent['deliveryState'],'queued')
            self.assertEqual(smtp.call_count,1)
            self.assertEqual(smtp.call_args.args[0]['To'],'fictional@example.org')
            self.assertEqual(sms.call_count,1)
            with care.connect(readonly=True) as connection:
                saved = checkout.get(connection,sent['linkReference'],desk.token(self.session))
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
