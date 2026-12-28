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
        self.assertEqual(payload['generation_config']['thinking_level'], 'low')
        self.assertIsInstance(payload['generation_config']['speech_config'], list)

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


if __name__ == '__main__':
    unittest.main()
