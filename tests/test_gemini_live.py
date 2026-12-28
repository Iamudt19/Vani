import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / 'server/voice'), str(root)]

import booking
import booking_forms
import care
import desk
import gemini_live
import public_api
import symptom_match


class GeminiLiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(care, 'db', Path(tmp.name) / 'test.sqlite'))
        self.enterContext(patch.dict(os.environ, {
            'VANI_STORAGE': 'sqlite',
            'VANI_DEMO_MODE': 'false',
            'GEMINI_API_KEY': 'test-key-never-sent-to-client',
            'TWILIO_ACCOUNT_SID': 'fixture',
            'TWILIO_AUTH_TOKEN': 'fixture',
            'TWILIO_PHONE_NUMBER': 'fixture',
        }))
        care._STATIC_CACHE.clear()
        care.setup()
        booking.setup()
        desk.setup()
        with care.connect() as c:
            c.insert('doctors', dict(
                id='D20', name='Mishra', specialty='Orthopedic',
                weekdays='012345', start=12, end=20, fee=700,
            ))
        self.sid = public_api.new_session()['session']
        self.addCleanup(booking_forms.clear, self.sid)
        self.addCleanup(symptom_match.clear_context, self.sid)

    def test_create_session_uses_v1beta_ephemeral_token(self):
        r1 = MagicMock(status_code=200)
        r1.json.return_value = {'id': 'int_123'}
        r2 = MagicMock(status_code=200)
        r2.json.return_value = {'auth_token': 'auth_tokens/ephemeral_xyz'}
        with patch.object(gemini_live.requests, 'post', side_effect=[r1, r2]) as mock_post:
            out = gemini_live.create_session(self.sid, 'en')
        self.assertEqual(out['interactionId'], 'int_123')
        self.assertEqual(out['authToken'], 'auth_tokens/ephemeral_xyz')
        self.assertNotIn('test-key-never-sent-to-client', str(out))
        first_call = mock_post.call_args_list[0]
        self.assertTrue(first_call.args[0].endswith('/v1beta/interactions'))
        payload = first_call.kwargs['json']
        self.assertEqual(payload['model'], 'gemini-live-1')
        self.assertIs(payload['store'], False)
        self.assertEqual(payload['generation_config']['thinking_level'], 'minimal')
        self.assertIsInstance(payload['generation_config']['speech_config'], list)
        # Preloaded hospital snapshot is embedded for zero-latency doctor answers
        self.assertIn('Dr. Mishra', payload['system_instruction'])
        self.assertIn('Dr. Kumar', payload['system_instruction'])
        self.assertIn('NEVER mention Gemini', payload['system_instruction'])

    def test_find_doctors_switches_on_time_and_excludes_declined(self):
        # Single orthopedic doctor recommendation
        res1 = gemini_live.execute_tool(self.sid, 'find_doctors', {'query': 'hand pain'})['result']
        self.assertEqual(res1['recommended_doctor']['surname'], 'Kumar')
        self.assertEqual(res1['other_options_count'], 1)

        # Monday at 14:00 (2 PM) automatically selects Dr. Mishra
        res2 = gemini_live.execute_tool(
            self.sid, 'find_doctors', {'query': 'hand pain', 'weekday': 'Monday', 'hour': 14}
        )['result']
        self.assertTrue(res2['exact_time_match'])
        self.assertEqual(res2['recommended_doctor']['surname'], 'Mishra')

        # Excluding Kumar returns Mishra
        res3 = gemini_live.execute_tool(
            self.sid, 'find_doctors', {'query': 'hand pain', 'exclude_names': ['Kumar']}
        )['result']
        self.assertEqual(res3['recommended_doctor']['surname'], 'Mishra')

    def test_get_available_slots_and_hospital_info(self):
        slots = gemini_live.execute_tool(
            self.sid, 'get_available_slots', {'doctor_name': 'Mishra', 'preferred_day': 'Monday'}
        )['result']
        self.assertTrue(slots['found'])
        self.assertGreater(len(slots['open_slots_ist']), 0)

        info = gemini_live.execute_tool(
            self.sid, 'hospital_info', {'question': 'What are OPD hours?'}
        )['result']
        self.assertIn('8 AM to 9 PM', info['answer'])

    def test_emergency_guidance_clears_state(self):
        with patch('payment_email.configured', return_value=True):
            booking_forms.route(self.sid, 'book an appointment')
        self.assertTrue(booking_forms.is_active(self.sid))
        out = gemini_live.execute_tool(self.sid, 'emergency_guidance', {'reason': 'chest pain'})
        self.assertTrue(out['result']['emergency'])
        self.assertIn('108', out['result']['guidance'])
        self.assertTrue(out['ui']['safety'])
        self.assertFalse(booking_forms.is_active(self.sid))

    def test_send_booking_form_email_clears_sms_draft_and_emails_form(self):
        with patch('payment_email.configured', return_value=True), \
                patch('payment_email.transmit') as mail:
            # Put a stuck SMS booking draft in booking_calls
            with care.connect() as c:
                c.insert('booking_calls', {
                    'session': self.sid,
                    'state': '{"service":"Doctor","resource":"D20","step":"mobile","name":"Alex Carey","age":26}',
                    'expires': booking.stamp() + 600,
                }, replace=True)
            out = gemini_live.execute_tool(
                self.sid, 'send_booking_form_email',
                {
                    'email': 'iamudt19@gmail.com',
                    'service': 'Doctor',
                    'doctor_name': 'Mishra',
                    'preferred_day': 'Tuesday',
                    'preferred_time': '11:00 AM',
                },
            )
            self.assertTrue(out['result']['ok'])
            self.assertTrue(out['result']['req_id'].startswith('REQ-'))
            self.assertEqual(out['ui']['emailPreview'], 'iamudt19@gmail.com')
            self.assertEqual(mail.call_count, 1)
            self.assertEqual(mail.call_args.args[0]['To'], 'iamudt19@gmail.com')
            with care.connect(readonly=True) as c:
                self.assertIsNone(c.select('booking_calls', ['1'], {'session': self.sid}).fetchone())

    def test_public_api_mobile_step_escape_hatch_sends_email_form(self):
        with patch('payment_email.configured', return_value=True), \
                patch('payment_email.transmit') as mail:
            with care.connect() as c:
                c.insert('booking_calls', {
                    'session': self.sid,
                    'state': '{"service":"Doctor","resource":"D20","step":"mobile","name":"Alex Carey"}',
                    'expires': booking.stamp() + 600,
                }, replace=True)
            res = public_api.answer(self.sid, 'send the form to iamudt19@gmail.com')
            self.assertTrue(res.get('formRequestId', '').startswith('REQ-'))
            self.assertEqual(mail.call_count, 1)
            self.assertEqual(mail.call_args.args[0]['To'], 'iamudt19@gmail.com')

    def test_book_and_email_payment_link_validates_day_and_sends_link(self):
        import checkout
        with care.connect() as c:
            c.insert('doctors', dict(
                id='D99', name='Das', specialty='Gastroenterologist',
                weekdays='135', start=10, end=14, fee=900,
            ))
        care._STATIC_CACHE.clear()
        with patch.dict(os.environ, {
            'RAZORPAY_MODE': 'test',
            'RAZORPAY_KEY_ID': 'rzp_test_example',
            'RAZORPAY_KEY_SECRET': 'example',
        }), patch('payment_email.configured', return_value=True), \
                patch('payment_email.transmit') as mail, \
                patch.object(checkout, 'client') as api:
            # Wednesday MUST be rejected for Dr. Das (works Tue/Thu/Sat)
            bad = gemini_live.execute_tool(
                self.sid, 'book_and_email_payment_link',
                {
                    'doctor_name': 'Das',
                    'preferred_day': 'Wednesday',
                    'preferred_time': '10:00 AM',
                    'patient_name': 'Udit',
                    'age': 22,
                    'mobile': '9123119694',
                    'email': 'iamudt19@gmail.com',
                },
            )['result']
            self.assertFalse(bad['ok'])
            self.assertIn('does NOT work on Wednesday', bad['error'])
            self.assertEqual(mail.call_count, 0)

            # Tuesday 11:00 AM books the slot & emails the Razorpay link directly!
            api.return_value.payment_link.create.return_value = {
                'id': 'plink_das', 'short_url': 'https://rzp.io/das11',
            }
            good = gemini_live.execute_tool(
                self.sid, 'book_and_email_payment_link',
                {
                    'doctor_name': 'Das',
                    'preferred_day': 'Tuesday',
                    'preferred_time': '11:00 AM',
                    'patient_name': 'Udit',
                    'age': 22,
                    'mobile': '9123119694',
                    'email': 'iamudt19@gmail.com',
                },
            )
            self.assertTrue(good['result']['ok'], good)
            self.assertEqual(good['result']['payment_link'], 'https://rzp.io/das11')
            self.assertEqual(good['result']['deposit_rupees'], 500)
            self.assertEqual(good['ui']['link'], 'https://rzp.io/das11')
            self.assertEqual(mail.call_count, 1)
            self.assertEqual(mail.call_args.args[0]['To'], 'iamudt19@gmail.com')
            self.assertIn('https://rzp.io/das11', mail.call_args.args[0].get_content())
            self.assertEqual(good['result']['status'], 'held_awaiting_payment')
            self.assertFalse(good['result']['confirmed'])
            self.assertEqual(good['result']['hold_minutes'], 10)
            self.assertIn('held for you for 10 minutes', good['result']['message'].lower())
            self.assertIn('released', good['result']['message'].lower())

            # Before payment: check_payment_status reports pending + minutes remaining
            created_params = api.return_value.payment_link.create.call_args.args[0]
            api.return_value.payment_link.fetch.return_value = dict(
                created_params, id='plink_das', status='created', amount_paid=0, payments=[]
            )
            pend = gemini_live.execute_tool(self.sid, 'check_payment_status', {})
            self.assertTrue(pend['result']['ok'])
            self.assertFalse(pend['result']['paid'])
            self.assertFalse(pend['result']['confirmed'])
            self.assertIn('payment is not updated', pend['result']['message'].lower())
            self.assertGreater(pend['result']['minutes_remaining'], 0)
            self.assertEqual(mail.call_count, 1)  # no confirmation email yet!

            # After payment captured in Razorpay: promotes to Confirmed & emails confirmation!
            api.return_value.payment_link.fetch.return_value = dict(
                created_params, id='plink_das', status='paid', amount_paid=50000,
                payments=[{'payment_id': 'pay_das_1', 'amount': 50000, 'status': 'captured'}]
            )
            api.return_value.payment.fetch.return_value = {
                'id': 'pay_das_1', 'amount': 50000, 'currency': 'INR',
                'status': 'captured', 'captured': True, 'amount_refunded': 0,
            }
            paid = gemini_live.execute_tool(self.sid, 'check_payment_status', {})
            self.assertTrue(paid['result']['paid'])
            self.assertTrue(paid['result']['confirmed'])
            self.assertTrue(paid['result']['confirmation_email_sent'])
            self.assertIn('permanently confirmed', paid['result']['message'].lower())
            self.assertEqual(mail.call_count, 2)  # 1 payment link + 1 multilingual QR confirmation email!
            conf_msg = mail.call_args.args[0]
            self.assertEqual(conf_msg['To'], 'iamudt19@gmail.com')
            plain_part = (conf_msg.get_body(preferencelist=('plain',)) or conf_msg).get_content()
            html_part = conf_msg.get_body(preferencelist=('html',))
            self.assertIn('ENGLISH', plain_part)
            self.assertIn('हिन्दी', plain_part)
            self.assertIn('HINGLISH', plain_part)
            self.assertIn('Udit', plain_part)
            self.assertIn('Dr. Das', plain_part)
            self.assertIn('Gastroenterologist', plain_part)
            self.assertIsNotNone(html_part)
            self.assertIn('cid:checkin_qr', html_part.get_content())
            inline_pngs = [
                part for part in conf_msg.walk()
                if part.get_content_type() == 'image/png' and part.get_content_disposition() == 'inline'
            ]
            self.assertEqual(len(inline_pngs), 1)
            self.assertGreater(len(inline_pngs[0].get_payload(decode=True)), 100)
            ref = good['result']['reference']
            with care.connect(readonly=True) as c:
                self.assertEqual(c.select('appointments', ['status'], {'id': ref}).fetchone()[0], 'Confirmed')

    def test_converse_turn_tool_loop_emergency_and_fallback(self):
        # 1. Deterministic emergency short-circuits WITHOUT calling Gemini HTTP
        with patch.object(gemini_live.requests, 'post') as mock_post:
            em = gemini_live.converse_turn(self.sid, 'I am having severe chest pain')
        mock_post.assert_not_called()
        self.assertTrue(em.get('safety'))
        self.assertIn('108', em['reply'])

        # 2. Multi-step function-calling loop (find_doctors -> final spoken reply)
        r1 = MagicMock(status_code=200)
        r1.json.return_value = {
            'candidates': [{'content': {'parts': [
                {'functionCall': {'name': 'find_doctors', 'args': {'query': 'hand pain', 'weekday': 'Monday', 'hour': 14}}}
            ]}}]
        }
        r2 = MagicMock(status_code=200)
        r2.json.return_value = {
            'candidates': [{'content': {'parts': [
                {'text': 'Dr. Mishra is available on Monday at 2 PM for 700 rupees. Would you like to book?'}
            ]}}]
        }
        with patch.object(gemini_live.requests, 'post', side_effect=[r1, r2]):
            res = gemini_live.converse_turn(self.sid, 'hand pain Monday at 2 PM')
        self.assertIn('Mishra', res['reply'])
        self.assertEqual(res['source'], 'Vani HD')
        gemini_live.clear_chat(self.sid)

        # 3. Graceful fallback to deterministic engine if API errors
        err_resp = MagicMock(status_code=503, text='Service Unavailable')
        with patch.object(gemini_live.requests, 'post', return_value=err_resp):
            fb = gemini_live.converse_turn(self.sid, 'I am having leg pain')
        self.assertIn('Kumar', fb['reply'])

    def test_booking_id_lookup_sends_email_otp_and_gates_details(self):
        import re
        import email_lookup
        with care.connect() as c:
            c.insert('appointments', dict(
                id='A88', patient='Udit Sharma', doctor='D05',
                date='2030-01-02', time='11:00', status='Confirmed',
            ))
            c.insert('appointment_contacts', dict(id='A88', mobile='9123119694', fee=700))
            c.insert('desk_payments', dict(
                reference='A88', token='tok-a88', amount=500,
                state='Test paid', preference='Email', notify_email='iamudt19@gmail.com',
            ))
        email_lookup.clear(self.sid)
        email_lookup._recent.clear()
        with patch('payment_email.configured', return_value=True), \
                patch('payment_email.transmit') as mail:
            # 1. Passing ONLY booking ID sends OTP to email and leaks ZERO private details
            start = gemini_live.execute_tool(self.sid, 'start_booking_lookup', {'booking_id': 'A88'})
            self.assertTrue(start['result']['otp_sent'])
            self.assertEqual(mail.call_count, 1)
            self.assertEqual(mail.call_args.args[0]['To'], 'iamudt19@gmail.com')
            self.assertNotIn('Udit Sharma', str(start))
            self.assertNotIn('9123119694', str(start))
            code = re.search(r'\b(\d{6})\b', mail.call_args.args[0].get_content())[1]

            # 2. Wrong OTP fails and leaks ZERO details
            wrong = gemini_live.execute_tool(self.sid, 'verify_booking_lookup_otp', {'code': '000000'})
            self.assertFalse(wrong['result']['verified'])
            self.assertNotIn('Udit Sharma', str(wrong))

            # 3. Correct OTP unlocks full verified booking details
            good = gemini_live.execute_tool(self.sid, 'verify_booking_lookup_otp', {'code': code})
            self.assertTrue(good['result']['verified'])
            self.assertIn('Udit Sharma', good['result']['message'])
            self.assertIn('Kumar', good['result']['message'])
            self.assertEqual(good['result']['bookings'][0]['reference'], 'A88')

            # 4. Spoken STT "815" resolves to real booking "A15" and sends Email OTP
            with care.connect() as c:
                c.insert('appointments', dict(
                    id='A15', patient='Test Caller', doctor='D05',
                    date='2030-01-03', time='10:00', status='Awaiting payment',
                ))
                c.insert('desk_payments', dict(
                    reference='A15', token='tok-a15', amount=500,
                    state='Pending', preference='Email', notify_email='a15@example.org',
                ))
            email_lookup.clear(self.sid)
            email_lookup._recent.clear()
            stt = gemini_live.execute_tool(self.sid, 'start_booking_lookup', {'booking_id': '815'})
            self.assertTrue(stt['result']['otp_sent'])
            self.assertEqual(mail.call_args.args[0]['To'], 'a15@example.org')
            self.assertNotIn('Test Caller', str(stt))

    def test_blood_test_direct_payment_link_and_qr_confirmation(self):
        import checkout
        with patch.dict(os.environ, {
            'RAZORPAY_MODE': 'test',
            'RAZORPAY_KEY_ID': 'rzp_test_example',
            'RAZORPAY_KEY_SECRET': 'example',
        }), patch('payment_email.configured', return_value=True), \
                patch('payment_email.transmit') as mail, \
                patch.object(checkout, 'client') as api:
            # Generic "Blood test" MUST ask which specific blood test first (no blind Rs 300 charge!)
            generic = gemini_live.execute_tool(
                self.sid, 'book_and_email_payment_link',
                {
                    'service': 'Lab',
                    'lab_test': 'Blood test',
                    'patient_name': 'Mathisha Pathirana',
                    'age': 21,
                    'mobile': '7480854044',
                    'email': 'iamudt19@gmail.com',
                },
            )
            self.assertFalse(generic['result']['ok'])
            self.assertIn('blood_test_options', generic['result'])
            self.assertEqual(mail.call_count, 0)

            # Specific blood test ("RBC count") charges its EXACT price (Rs 200)!
            api.return_value.payment_link.create.return_value = {
                'id': 'plink_lab', 'short_url': 'https://rzp.io/lab200',
            }
            res = gemini_live.execute_tool(
                self.sid, 'book_and_email_payment_link',
                {
                    'service': 'Lab',
                    'lab_test': 'RBC count',
                    'patient_name': 'Mathisha Pathirana',
                    'age': 21,
                    'mobile': '7480854044',
                    'email': 'iamudt19@gmail.com',
                },
            )
            self.assertTrue(res['result']['ok'], res)
            self.assertTrue(res['result']['reference'].startswith('LAB-'))
            self.assertEqual(res['result']['deposit_rupees'], 200)
            self.assertEqual(res['result']['payment_link'], 'https://rzp.io/lab200')
            self.assertIn('held for you for 10 minutes', res['result']['message'].lower())
            self.assertEqual(mail.call_count, 1)
            self.assertEqual(mail.call_args.args[0]['To'], 'iamudt19@gmail.com')

            created_params = api.return_value.payment_link.create.call_args.args[0]
            api.return_value.payment_link.fetch.return_value = dict(
                created_params, id='plink_lab', status='paid', amount_paid=20000,
                payments=[{'payment_id': 'pay_lab_1', 'amount': 20000, 'status': 'captured'}]
            )
            api.return_value.payment.fetch.return_value = {
                'id': 'pay_lab_1', 'amount': 20000, 'currency': 'INR',
                'status': 'captured', 'captured': True, 'amount_refunded': 0,
            }
            paid = gemini_live.execute_tool(self.sid, 'check_payment_status', {})
            self.assertTrue(paid['result']['paid'])
            self.assertTrue(paid['result']['confirmed'])
            self.assertEqual(mail.call_count, 2)
            conf_plain = (mail.call_args.args[0].get_body(preferencelist=('plain',)) or mail.call_args.args[0]).get_content()
            self.assertIn('Mathisha Pathirana', conf_plain)
            self.assertIn('RBC count', conf_plain)
            self.assertIn('हिन्दी', conf_plain)

    def test_synthesize_tts_and_audio_cache(self):
        import base64
        sample_wav = b'RIFF' + b'\x00' * 40
        tts_resp = MagicMock(status_code=200)
        tts_resp.json.return_value = {
            'steps': [{'type': 'model_output', 'content': [
                {'type': 'audio', 'data': base64.b64encode(sample_wav).decode('ascii')}
            ]}]
        }
        with patch.object(gemini_live.requests, 'post', return_value=tts_resp) as mock_post:
            wav = gemini_live.synthesize_tts('Hello from CarePlus Hospital.')
        self.assertEqual(wav, sample_wav)
        sent_body = mock_post.call_args.kwargs['json']
        self.assertEqual(sent_body['model'], 'gemini-3.8-flash-lite-tts')
        self.assertEqual(sent_body['response_format'], {'type': 'audio'})
        cid = gemini_live.cache_audio(wav)
        self.assertEqual(gemini_live.get_audio(cid), sample_wav)
        self.assertIsNone(gemini_live.get_audio('missing-id'))


if __name__ == '__main__':
    unittest.main()
