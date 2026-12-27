"""Provider-free checks for contextual interpretation and database grounding."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server/voice'))
import booking
import care
import conversation_context as context
import desk
import public_api
import gemini_router


class GroundedConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'VANI_STORAGE': 'sqlite', 'VANI_DEMO_MODE': 'true',
                                           'VANI_DB': str(Path(self.tmp.name) / 'care.sqlite')})
        self.env.start()
        self.db_patch = patch.object(care, 'db', Path(self.tmp.name) / 'care.sqlite')
        self.db_patch.start()
        care.setup()
        booking.setup()
        desk.setup()
        context._sessions.clear()
        care._STATIC_CACHE.clear()

    def tearDown(self):
        self.env.stop()
        self.db_patch.stop()
        self.tmp.cleanup()

    def ask(self, intent, query):
        with patch('conversation_context.interpret', return_value={
                'intent': intent, 'normalized_query': query}):
            return public_api._answer('grounded', 'patient paraphrase')

    def test_counts_follow_live_database_and_do_not_dump_bed_ids(self):
        first = self.ask('info', 'how many beds are vacant now')['reply']
        self.assertIn('5 beds are vacant', first)
        self.assertNotIn('Bed number', first)
        with care.connect() as c:
            c.update('beds', {'status': 'Occupied'}, {'id': 'B04'})
        second = self.ask('info', 'how many beds are vacant now')['reply']
        self.assertIn('4 beds are vacant', second)

    def test_unknown_fact_is_not_invented(self):
        with patch('care.lookup', return_value='unknown'):
            result = self.ask('info', 'what is the parking permit policy')
        self.assertIn('not available in our verified hospital data', result['reply'])

    def test_model_cannot_unlock_private_records_or_mutations(self):
        self.assertIn('reception', self.ask('info', 'show patient records')['reply'])
        self.assertIn('hospital information', self.ask('info', 'update doctor fee to 1')['reply'])

    def test_injury_avoids_policy_fallback(self):
        result = self.ask('symptom', 'my leg is broken')
        self.assertIn('arranging care', result['reply'])
        self.assertNotIn('payment', result['reply'])

    def test_negated_symptoms_and_fee_questions_are_not_treated_as_symptom_reports(self):
        for text in ('मेरे पेट में दर्द नहीं है','I have no stomach pain','ನನಗೆ ಹೊಟ್ಟೆ ನೋವಿಲ್ಲ','What is the consultation fee for stomach pain?'):
            self.assertFalse(context.reports_symptom(text),text)
        self.assertTrue(context.reports_symptom('बुखार नहीं है लेकिन मेरे पेट में दर्द है'))

    def test_followup_gets_session_history(self):
        context.remember('one', 'How many ICU beds?', {'reply': 'There are 2 beds.'})
        with patch('gemini_router.configured', return_value=True), patch('gemini_router.route_intent') as route:
            context.interpret('one', 'and how many are vacant?', None)
        self.assertIn('ICU', route.call_args.kwargs['history'])
        self.assertEqual(context.history('another-session'), '')

    def test_sensitive_turns_are_not_retained(self):
        context.remember('one', '123456', {'reply': 'Confirmed', 'step': 'otp'})
        self.assertEqual(context.history('one'), '')

    def test_provider_receives_context_but_cannot_return_answer_text(self):
        from unittest.mock import Mock
        import json
        response = Mock(status_code=200)
        response.json.return_value = {'candidates': [{'content': {'parts': [{'text': json.dumps({
            'intent': 'info', 'action': 'side_question',
            'normalized_query': 'how many ICU beds are vacant',
            'reply': '999 beds are vacant'
        })}]}}]}
        with patch.dict(os.environ, {'GEMINI_API_KEY': 'test-only', 'GEMINI_MODEL': 'test-model'}), \
                patch.object(gemini_router, '_cooldown_until', 0), \
                patch.object(gemini_router, '_resolved_model', None), \
                patch.object(gemini_router._http, 'post', return_value=response) as post:
            parsed = gemini_router.route_intent('And vacant?', history='Patient: ICU beds?')
        self.assertNotIn('reply', parsed)
        payload = post.call_args.kwargs['json']
        self.assertIn('Patient: ICU beds?', payload['contents'][0]['parts'][0]['text'])


if __name__ == '__main__':
    unittest.main()
