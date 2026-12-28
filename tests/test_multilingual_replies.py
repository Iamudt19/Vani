"""Language changes preserve booking state, consent, and verified reply data."""
import os
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'server' / 'voice'))
import booking
import care
import desk
import language
import public_api


class MultilingualRepliesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {
            'VANI_STORAGE': 'sqlite', 'VANI_DEMO_MODE': 'true', 'RENDER': 'true',
            'VANI_OLLAMA_ENABLED': 'false', 'GEMINI_API_KEY': '',
            'GMAIL_ADDRESS': '', 'GMAIL_APP_PASSWORD': '',
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        db = patch.object(care, 'db', Path(self.tmp.name) / 'test.sqlite')
        db.start()
        self.addCleanup(db.stop)
        care._STATIC_CACHE.clear()
        self.addCleanup(care._STATIC_CACHE.clear)
        care.setup()
        booking.setup()
        desk.setup()
        self.sid = str(uuid4())

    def ask(self, question, lang='en'):
        return public_api.answer(self.sid, question, lang=lang)

    def test_three_languages_can_switch_in_one_session(self):
        for question, lang, script in (
            ('hello', 'en', 'CarePlus'),
            ('हिंदी में बोलो', 'hi', 'हिंदी'),
            ('कौन सा अस्पताल है', 'hi', 'आप'),
            ('ಕನ್ನಡದಲ್ಲಿ ಮಾತನಾಡಿ', 'kn', 'ಕನ್ನಡ'),
            ('ನಮಸ್ಕಾರ', 'kn', 'ನೀವು'),
            ('Please reply in English', 'en', 'English'),
            ('Which hospital is this?', 'en', 'CarePlus'),
        ):
            with self.subTest(question=question):
                result = self.ask(question)
                self.assertEqual(result['detectedLang'], lang)
                self.assertIn(script, result['reply'])

    def test_english_sentence_switches_back_without_a_language_command(self):
        self.ask('ಕನ್ನಡದಲ್ಲಿ ಮಾತನಾಡಿ')
        result = self.ask('What are the hospital hours?')
        self.assertEqual(result['detectedLang'], 'en')
        self.assertIn('OPD', result['reply'])

    def test_reply_metadata_overrides_defaults_without_losing_reply(self):
        result=booking.result('नमस्ते',topic='hospital',source='CarePlus')
        self.assertEqual(result['reply'],'नमस्ते')
        self.assertEqual(result['topic'],'hospital')

    def test_mixed_hindi_introduction_returns_a_reply(self):
        result=self.ask('I am रवि','hi')
        self.assertIn('रवि',result['reply'])
        self.assertEqual(result['detectedLang'],'hi')

    def test_stomach_pain_report_does_not_depend_on_model_classification(self):
        with patch('conversation_context.interpret',return_value={'intent':'info','normalized_query':'hospital information'}) as interpret:
            result=self.ask('मेरा पेट दर्द कर रहा है','hi')
        interpret.assert_not_called()
        self.assertEqual(result.get('topic'), 'doctors')
        self.assertIn('डॉक्टर',result['reply'])
        self.assertIn('मदद',result['reply'])
        self.assertNotIn('जानकारी नहीं',result['reply'])
        self.assertNotIn('booking',result)
        self.assertNotIn('handoff',result)

    def test_symptom_detour_keeps_booking_state_and_replies_about_symptom(self):
        self.ask('book a general bed')
        with care.connect(readonly=True) as connection:
            before=connection.select('booking_calls',None,{'session':self.sid}).fetchone()
        result=self.ask('मेरे पेट में दर्द है','hi')
        self.assertEqual(result['step'],'arrival')
        self.assertIn('डॉक्टर',result['reply'])
        self.assertNotIn('कब आएँगे',result['reply'])
        with care.connect(readonly=True) as connection:
            self.assertEqual(before,connection.select('booking_calls',None,{'session':self.sid}).fetchone())

    def test_symptoms_receive_a_localized_care_offer(self):
        for text,lang,word in [('My stomach hurts','en','doctor'),('Mere pet mein dard hai','hinglish','डॉक्टर'),('ನನಗೆ ಹೊಟ್ಟೆ ನೋವು','kn','ವೈದ್ಯ')]:
            with self.subTest(lang=lang):
                result=self.ask(text,lang)
                self.assertEqual(result.get('topic'), 'doctors')
                self.assertIn('Singh',result['reply'])

    def test_emergency_takes_priority_over_stomach_pain_offer(self):
        result=self.ask('मेरे पेट में दर्द है और मुझे chest pain है','hi')
        self.assertTrue(result['safety'])
        self.assertIn('112',result['reply'])
        self.assertFalse(result.get('symptom'))

    def test_hindi_tomorrow_ten_am_is_saved_and_acknowledged(self):
        self.assertEqual(self.ask('book a general bed')['step'],'arrival')
        # A model misclassification must not override a valid arrival answer.
        with patch('conversation_context.interpret', return_value={'intent':'info','normalized_query':'hospital hours'}) as interpret:
            result=self.ask('कल सुबह दस बजे','hi')
        interpret.assert_not_called()
        self.assertEqual(result['step'],'days')
        self.assertIn('समय',result['reply'])
        self.assertIn('10:00',result['reply'])
        self.assertIn('सुबह',result['reply'])
        self.assertIn('कितने दिनों',result['reply'])
        with care.connect(readonly=True) as connection:
            row=connection.select('booking_calls',['state'],{'session':self.sid}).fetchone()
        arrival=dt.datetime.fromtimestamp(json.loads(row[0])['arrival'],care.now().tzinfo)
        self.assertEqual(arrival.date(),care.now().date()+dt.timedelta(days=1))
        self.assertEqual((arrival.hour,arrival.minute),(10,0))
        self.assertNotIn('booking',result)

    def test_hindi_date_then_time_does_not_ask_for_the_day_again(self):
        self.ask('book a general bed')
        result=self.ask('कल','hi')
        self.assertEqual(result['step'],'arrival')
        self.assertIn('कितने बजे',result['reply'])
        self.assertNotIn('जैसे कल',result['reply'])
        result=self.ask('सुबह दस बजे','hi')
        self.assertEqual(result['step'],'days')
        self.assertIn('10:00',result['reply'])
        self.assertIn('सुबह',result['reply'])
        self.assertIn('कितने दिनों',result['reply'])

    def test_hindi_time_wording_variants_keep_ten_am(self):
        for text in ('कल सुबह दस बजे','कल सुबह १० बजे','कल सुबह 10:00 बजे','कल सुबह के दस बजे','मैं कल सुबह दस बजे आऊंगा।'):
            self.assertIn('10',language.normalize(text,'arrival'))
            value=booking.parse_arrival(language.normalize(text,'arrival'))
            self.assertIsNotNone(value,text)
            arrival=dt.datetime.fromtimestamp(value,care.now().tzinfo)
            self.assertEqual((arrival.hour,arrival.minute),(10,0),text)

    def test_switch_does_not_change_booking_or_confirm_it(self):
        result = self.ask('book a doctor appointment')
        self.assertEqual(result['step'], 'doctor')
        with care.connect(readonly=True) as connection:
            before = connection.select('booking_calls', None, {'session': self.sid}).fetchone()
            count = connection.select('appointments', ['count(*)']).fetchone()[0]
        for command in ('Please reply in Kannada', 'Please reply in Hindi', 'Please reply in English'):
            result = self.ask(command)
            self.assertEqual(result['step'], 'doctor')
            self.assertEqual(result['service'], 'Doctor')
            self.assertNotIn('booking', result)
        with care.connect(readonly=True) as connection:
            self.assertEqual(before, connection.select('booking_calls', None, {'session': self.sid}).fetchone())
            self.assertEqual(count, connection.select('appointments', ['count(*)']).fetchone()[0])

    def test_kannada_doctor_booking_and_cancel_use_existing_workflow(self):
        result = self.ask('ನನಗೆ ವೈದ್ಯರನ್ನು ಭೇಟಿಯಾಗಬೇಕು')
        self.assertEqual(result['detectedLang'], 'kn')
        self.assertEqual(result['step'], 'doctor')
        self.assertIn('ವೈದ್ಯ', result['reply'])
        result = self.ask('ರದ್ದು ಮಾಡಿ')
        self.assertIn('ನಿಲ್ಲಿ', result['reply'])
        with care.connect(readonly=True) as connection:
            self.assertIsNone(connection.select('booking_calls', ['state'], {'session': self.sid}).fetchone())

    def test_safety_guidance_is_localized_in_both_indian_languages(self):
        for question, lang, word in (('ಎದೆ ನೋವು', 'kn', 'ಕಾಯಬೇಡಿ'), ('chest pain', 'hi', 'इंतज़ार')):
            result = self.ask(question, lang)
            self.assertTrue(result['safety'])
            self.assertEqual(result['detectedLang'], lang)
            self.assertIn('112', result['reply'])
            self.assertIn(word, result['reply'])

    def test_short_names_numbers_and_email_do_not_reset_language(self):
        for text in ('123456', '9876543210', 'name@example.org', 'Ravi Kumar', 'yes'):
            self.assertEqual(language.detect_language(text, 'kn'), 'kn')
        self.assertEqual(language.normalize('ನನ್ನ ಹೆಸರು ರವಿ ಕುಮಾರ್', 'name'), 'ರವಿ ಕುಮಾರ್')
        self.assertEqual(language.normalize('ಎರಡು', 'days'), '2')

    def test_localization_preserves_private_and_payment_metadata(self):
        payload = booking.result('Please contact reception for patient records.', step='', reference='A1001', amount=500)
        for lang, word in (('kn', 'ಅನುಮತಿ'), ('hi', 'अनुमति')):
            translated = language.translate(dict(payload), lang)
            self.assertIn(word, translated['reply'])
            self.assertEqual(translated['reference'], 'A1001')
            self.assertEqual(translated['amount'], 500)

    def test_kannada_form_delivery_preserves_code_and_destination(self):
        result = language.translate(booking.result(
            'Done! Sent your booking form link to r***@example.org. Your 4-digit code is 1 2 3 4. '
            'Open the email to review and complete the remaining details. The form link is not a booking or payment confirmation. Use the 4-digit code to check its status.',
            formRequestId='REQ-1234'), 'kn')
        self.assertIn('ಇಮೇಲ್', result['reply'])
        self.assertIn('r***@example.org', result['reply'])
        self.assertIn('1 2 3 4', result['reply'])
        self.assertNotIn('payment confirmation', result['reply'])
        self.assertEqual(result['formRequestId'], 'REQ-1234')

    def test_kannada_never_falls_back_to_english_server_voice(self):
        from server.voice.tts_runtime import SpeechRuntime, SpeechUnavailable
        for mode in ('kokoro', 'cartesia', 'elevenlabs'):
            runtime = SpeechRuntime(Path(self.tmp.name), public=True, mode=mode)
            with self.assertRaises(SpeechUnavailable) as caught:
                runtime._render_audio('ನಮಸ್ಕಾರ', 'kn_soumya', .9, 2)
            self.assertEqual(caught.exception.code, 'kannada_voice_unavailable')


if __name__ == '__main__':
    unittest.main()
