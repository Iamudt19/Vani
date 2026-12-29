import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / 'server/voice'), str(root)]

import booking
import booking_forms as forms
import care
import desk
import email_lookup
import public_api
import symptom_match


class HumanizedTranscriptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(care, 'db', Path(tmp.name) / 'test.sqlite'))
        self.enterContext(patch.dict(os.environ, {
            'VANI_STORAGE': 'sqlite',
            'VANI_DEMO_MODE': 'false',
            'RAZORPAY_MODE': 'test',
            'RAZORPAY_KEY_ID': 'rzp_test_example',
            'RAZORPAY_KEY_SECRET': 'example',
            'TWILIO_ACCOUNT_SID': 'fixture',
            'TWILIO_AUTH_TOKEN': 'fixture',
            'TWILIO_PHONE_NUMBER': 'fixture',
        }))
        self.enterContext(patch('payment_email.configured', return_value=True))
        care._STATIC_CACHE.clear()
        care.setup()
        booking.setup()
        desk.setup()
        # Add Gastroenterologist under a NON-D11 ID to prove specialty-first matching
        with care.connect() as c:
            c.insert('doctors', dict(
                id='D99', name='Das', specialty='Gastroenterologist',
                weekdays='135', start=10, end=14, fee=900,
            ))
        self.sid = public_api.new_session()['session']
        self.addCleanup(forms.clear, self.sid)
        self.addCleanup(email_lookup.clear, self.sid)
        self.addCleanup(symptom_match.clear_context, self.sid)

    def ask(self, text, lang='en'):
        return public_api.answer(self.sid, text, lang=lang)

    def test_full_reported_transcript_fixed(self):
        # Turn 1: stomach pain -> empathetic + live DB match even on non-D11 ID
        r1 = self.ask('I am having stomach pain.')
        self.assertIn('Das', r1['reply'])
        self.assertIn('Gastroenterologist', r1['reply'])
        self.assertIn('900', r1['reply'])
        self.assertIn('sorry', r1['reply'].lower())
        self.assertIn("can't diagnose", r1['reply'].lower())
        self.assertIn('are you okay with dr. das', r1['reply'].lower())

        # Turn 2: leg pain -> Orthopedic (Dr. Kumar), never "could not find"
        r2 = self.ask('I am having leg pain.')
        self.assertNotIn('could not find', r2['reply'].lower())
        self.assertIn('Kumar', r2['reply'])
        self.assertIn('Orthopedic', r2['reply'])

        # Turn 3: repeat stomach pain -> natural repeat acknowledgement
        r3 = self.ask('I am having stomach pain.')
        self.assertIn('Das', r3['reply'])
        r3b = self.ask('I am having stomach pain.')
        self.assertIn('still here', r3b['reply'].lower())
        self.assertNotEqual(r3['reply'], r3b['reply'])

        # Turn 4: Ok Google -> polite assistant redirect, never DB error
        r4 = self.ask('Ok Google')
        self.assertNotIn('could not find', r4['reply'].lower())
        self.assertIn('Vani', r4['reply'])

        # Turn 5: "Open appointment..." -> booking flow, NOT "patient records"
        r5 = self.ask('Open appointment for doctors for me on Tuesday at 10:00 a.m.')
        self.assertNotIn('patient records', r5['reply'].lower())
        self.assertEqual(r5.get('step'), 'choose-mode')
        self.assertEqual(r5.get('service'), 'Doctor')

        # Turn 6: book an appointment -> enters choose-mode remembering Dr. Das
        r6 = self.ask('book an appointment')
        self.assertEqual(r6.get('step'), 'choose-mode')
        self.assertIn('Das', r6['reply'])

        # Turn 7: chest pain -> urgent 108 + 24-hour Emergency + CLEARS stale state
        r7 = self.ask('I am having chest pain.')
        self.assertTrue(r7.get('safety'))
        self.assertIn('108', r7['reply'])
        self.assertIn('emergency services', r7['reply'].lower())
        self.assertFalse(forms.is_active(self.sid))

        # Turn 8: stomach pain right after emergency -> NOT trapped in choose-mode!
        r8 = self.ask('I am having stomach pain.')
        self.assertNotEqual(r8.get('step'), 'choose-mode')
        self.assertIn('Das', r8['reply'])

        # Turn 9: book -> choose-mode remembers Dr. Das -> "here" skips doctor prompt!
        r9a = self.ask('book an appointment')
        self.assertEqual(r9a.get('step'), 'choose-mode')
        self.assertIn('Das', r9a['reply'])
        r9b = self.ask('I want to give details here.')
        self.assertEqual(r9b.get('step'), 'time')
        self.assertIn('Das', r9b['reply'])

    def test_yes_after_symptom_suggestion_starts_booking(self):
        r1 = self.ask('I am having leg pain.')
        self.assertIn('Kumar', r1['reply'])
        r2 = self.ask('yes please')
        self.assertEqual(r2.get('step'), 'choose-mode')
        self.assertIn('Kumar', r2['reply'])
        r3 = self.ask('here')
        self.assertEqual(r3.get('step'), 'time')
        self.assertIn('Kumar', r3['reply'])

    def test_symptom_during_choose_mode_does_not_loop(self):
        r1 = self.ask('book an appointment')
        self.assertEqual(r1.get('step'), 'choose-mode')
        r2 = self.ask('I am having leg pain.')
        self.assertIn('Kumar', r2['reply'])
        self.assertIn('Orthopedic', r2['reply'])
        self.assertEqual(r2.get('step'), 'choose-mode')
        # Following with "here" carries Dr. Kumar straight to the time step
        r3 = self.ask('here')
        self.assertEqual(r3.get('step'), 'time')
        self.assertIn('Kumar', r3['reply'])

    def test_missing_specialty_falls_back_to_general_physician(self):
        r = self.ask('I have a skin rash and itching.')
        self.assertNotIn('could not find', r['reply'].lower())
        self.assertIn('Singh', r['reply'])
        self.assertIn('General Physician', r['reply'])

    def test_hinglish_symptom_match(self):
        r = self.ask('mujhe pair me dard hai')
        self.assertNotIn('could not find', r['reply'].lower())
        self.assertIn('Kumar', r['reply'])

    def test_privacy_guards_preserved(self):
        for q in ('Show all patient records', 'How many appointments tomorrow?', 'appointments'):
            with self.subTest(q=q):
                reply = self.ask(q)['reply']
                self.assertIn('reception', reply.lower())
                self.assertNotIn('A01', reply)

    def test_spoken_email_variants_and_safety(self):
        import payment_email
        cases = {
            'udit add gmail.com': 'udit@gmail.com',
            'udit add gmail dot com': 'udit@gmail.com',
            'udit at the rate gmail dot com': 'udit@gmail.com',
            'u d i t at gmail dot com': 'udit@gmail.com',
            'udit at gmail com': 'udit@gmail.com',
            'udit gmail.com': 'udit@gmail.com',
            'udit dot kumar add yahoo dot co dot in': 'udit.kumar@yahoo.co.in',
            'my email is udit.sharma@gmail.com': 'udit.sharma@gmail.com',
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(payment_email.address(raw), expected)
                self.assertEqual(payment_email.extract_email(raw), expected)
        # Ensure normal phrase containing "add" is never turned into an email
        self.assertIsNone(payment_email.address('add me to the list'))
        self.assertIsNone(payment_email.extract_email('add gmail.com'))

    def test_symptom_then_book_for_me_and_natural_slot_accept(self):
        r1 = self.ask('I am having stomach pain.')
        self.assertIn('Das', r1['reply'])
        # "Ok book for me on Tuesday 10:00 a.m." carries remembered Dr. Das
        r2 = self.ask('Ok book for me on Tuesday 10:00 a.m.')
        self.assertEqual(r2.get('step'), 'choose-mode')
        self.assertEqual(r2.get('service'), 'Doctor')
        self.assertIn('Das', r2['reply'])
        # Choose voice -> goes straight past doctor prompt
        r3 = self.ask('I want to give the details here.')
        self.assertIn(r3.get('step'), ('time', 'name'))
        self.assertIn('Das', r3['reply'])
        # Test natural acceptance of offered slot on a fresh Dr. Das booking
        forms.clear(self.sid)
        booking.end(self.sid)
        self.ask('book me an appointment for Dr Das')
        r4 = self.ask('I want to give the details here.')
        self.assertEqual(r4.get('step'), 'time')
        r5 = self.ask('ok book me that for that day')
        self.assertEqual(r5.get('step'), 'name')
        self.assertIn('email', r5['reply'].lower())
        self.assertIn('age', r5['reply'].lower())
        self.assertIn('mobile', r5['reply'].lower())

    def test_one_shot_details_any_order_edit_and_email_confirm(self):
        import re
        import checkout
        import delivery
        import durable_jobs
        with patch.object(delivery, 'send', return_value='SMfixture') as sms, \
                patch.object(checkout, 'client') as api, \
                patch('payment_email.transmit') as mail:
            self.ask('book me an appointment for Dr Das')
            self.assertEqual(self.ask('here')['step'], 'time')
            self.assertEqual(self.ask('ok book me that for that day')['step'], 'name')
            # Provide ALL details in scrambled natural order + STT email "add gmail.com"
            r = self.ask("I am Udit, my phone number is 9876543210, I'm 22 years old, my email is udit add gmail.com")
            self.assertEqual(r['step'], 'otp')
            sms.assert_not_called()
            self.assertEqual(mail.call_count, 1)
            code = re.search(r'code is:\s*(\d{6})', mail.call_args.args[0].get_content())[1]
            # Verify OTP -> summary includes ALL captured details
            rev = self.ask(code)
            self.assertEqual(rev['step'], 'confirm')
            self.assertIn('Udit', rev['reply'])
            self.assertIn('22', rev['reply'])
            self.assertIn('udit@gmail.com', rev['reply'])
            # Single-field edits on confirm update ONLY the requested field
            e1 = self.ask('change my age to 23')
            self.assertEqual(e1['step'], 'confirm')
            self.assertIn('23', e1['reply'])
            self.assertIn('Udit', e1['reply'])
            self.assertIn('udit@gmail.com', e1['reply'])
            e2 = self.ask('change my email to udit.kumar add gmail.com')
            self.assertEqual(e2['step'], 'confirm')
            self.assertIn('udit.kumar@gmail.com', e2['reply'])
            self.assertIn('23', e2['reply'])
            e3 = self.ask('change my name to Udit Kumar')
            self.assertEqual(e3['step'], 'confirm')
            self.assertIn('Udit Kumar', e3['reply'])
            self.assertIn('udit.kumar@gmail.com', e3['reply'])
            # Confirming skips blank email prompt and goes straight to email-confirm
            ec = self.ask('confirm')
            self.assertEqual(ec['step'], 'email-confirm')
            self.assertEqual(ec.get('emailPreview'), 'udit.kumar@gmail.com')
            self.assertEqual(self.ask('yes')['step'], 'checkout')
            api.return_value.payment_link.create.return_value = {
                'id': 'plink_udit', 'short_url': 'https://rzp.io/udit',
            }
            sent = self.ask('pay online')
            self.assertEqual(sent['link'], 'https://rzp.io/udit')
            durable_jobs.run_once()
            self.assertEqual(mail.call_count, 2)  # 1st: Email OTP, 2nd: payment link email
            self.assertEqual(mail.call_args.args[0]['To'], 'udit.kumar@gmail.com')

    def test_hand_pain_one_doctor_slot_switch_and_mid_call_hello(self):
        # Add a second Orthopedic doctor (Dr. Mishra, Mon-Sat 12 PM to 8 PM)
        with care.connect() as c:
            c.insert('doctors', dict(
                id='D20', name='Mishra', specialty='Orthopedic',
                weekdays='012345', start=12, end=20, fee=700,
            ))
        care._STATIC_CACHE.clear()

        # 1. Suggests ONLY ONE doctor (Dr. Kumar, NOT both Kumar and Mishra!)
        r1 = self.ask('I am having hand pain')
        self.assertIn('Kumar', r1['reply'])
        self.assertNotIn('Mishra', r1['reply'])
        self.assertIn('another doctor', r1['reply'].lower())

        # 2. "On Monday at like 14" switches automatically to Dr. Mishra (12 PM-8 PM)
        #    and does NOT dump all doctors!
        r2 = self.ask('On Monday at like 14')
        self.assertIn('Mishra', r2['reply'])
        self.assertIn('2 PM', r2['reply'])
        self.assertNotIn('doctors scheduled', r2['reply'].lower())

        # 3. "Okay hello" continues naturally instead of replaying welcome menu!
        r3 = self.ask('Okay hello')
        self.assertIn('Mishra', r3['reply'])
        self.assertNotIn("you're speaking with careplus", r3['reply'].lower())

        # 4. Saying "yes" starts booking Dr. Mishra with the remembered day/time
        r4 = self.ask('yes')
        self.assertEqual(r4.get('step'), 'choose-mode')
        self.assertIn('Mishra', r4['reply'])

        # 5. Declining first doctor ("another doctor") offers the next matching doctor
        forms.clear(self.sid)
        symptom_match.clear_context(self.sid)
        first = self.ask('I am having hand pain')
        self.assertIn('Kumar', first['reply'])
        second = self.ask('no, another doctor')
        self.assertIn('Mishra', second['reply'])
        self.assertNotIn('Kumar', second['reply'])

    def test_bare_date_never_dumps_fifteen_doctors(self):
        with care.connect() as c:
            for idx, name in enumerate(('A', 'B', 'C', 'D', 'E'), 30):
                c.insert('doctors', dict(
                    id=f'D{idx}', name=f'Doc{name}', specialty='Dermatologist',
                    weekdays='012345', start=10, end=14, fee=600,
                ))
        care._STATIC_CACHE.clear()
        r = care.answer('Who works on Monday?', public=True)['reply']
        self.assertIn('which specialty or symptom', r.lower())
        self.assertNotIn('DocE', r)


if __name__ == '__main__':
    unittest.main()
