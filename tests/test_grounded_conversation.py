"""Provider-free checks for contextual interpretation and database grounding."""
import os
import sys
import tempfile
import threading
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
import v8_directory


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

    def test_clear_directory_question_skips_remote_interpretation(self):
        with patch('conversation_context.interpret', side_effect=AssertionError('Unexpected provider wait')):
            result = public_api.answer('fast-info', 'When is the hospital open?')
        self.assertIn('8 AM', result['reply'])

    def test_interpretation_is_reused_only_within_one_turn(self):
        with patch('conversation_context._interpret', return_value=None) as interpret:
            with context.turn_scope():
                context.interpret('s', 'unclear question', None)
                context.interpret('s', 'unclear question', None)
            with context.turn_scope():
                context.interpret('s', 'unclear question', None)
            self.assertEqual(interpret.call_count, 2)

    def test_context_includes_safe_current_selections(self):
        import json
        draft = (json.dumps(dict(step='time', service='Doctor',
                                 preferred_day='2026-12-29', offer=1798529400,
                                 name='Private Patient', mobile='9876543210',
                                 otp='123456', email='private@example.com')),)
        context.remember('context-state', 'Doctor Sharma fees?', {'reply': '800 rupees.'})
        with patch('gemini_router.configured', return_value=True), \
                patch('gemini_router.route_intent') as route:
            context.interpret('context-state', 'Make it afternoon', draft)
        history = route.call_args.kwargs['history']
        self.assertIn('Doctor Sharma', history)
        self.assertIn('2026-12-29', history)
        for private in ('Private Patient', '9876543210', '123456', 'private@example.com'):
            self.assertNotIn(private, history)

    def test_sensitive_answer_not_saved_when_step_changes(self):
        context.remember('private-transition', 'Private Patient',
                         {'reply': 'Give a future date.', 'step': 'time'},
                         previous_step='name')
        self.assertEqual(context.history('private-transition'), '')

    def test_private_steps_bypass_all_context_interpretation(self):
        import json
        with patch('gemini_router.configured', return_value=True), \
                patch('gemini_router.route_intent') as route:
            for step in context._private_steps:
                self.assertIsNone(context.interpret('private', 'yes', (json.dumps({'step': step}),)))
        route.assert_not_called()

    def test_context_expiry_and_turn_limit(self):
        with patch('conversation_context.time.monotonic', return_value=100):
            for index in range(8):
                context.remember('bounded', f'Question {index}', {'reply': 'Answer'})
            self.assertNotIn('Question 1', context.history('bounded'))
            self.assertIn('Question 7', context.history('bounded'))
        with patch('conversation_context.time.monotonic', return_value=1901):
            self.assertEqual(context.history('bounded'), '')

    def test_v8_fee_requires_current_database_match(self):
        with patch('v8_directory.live',return_value=None):
            result = public_api.answer('v8-fee','What is the fee for Dr. Sharma?')
            self.assertEqual(result.get('replyModel'),'vani-v8-cached')
            self.assertIn('800',result['reply'])
            with care.connect() as c:
                c.update('doctors',{'fee':817},{'id':'D01'})
            changed = public_api.answer('v8-fee','What is the fee for Dr. Sharma?')
            self.assertNotIn('replyModel',changed)
            self.assertIn('817',changed['reply'])

    @patch.dict(os.environ, VANI_V8_HOST='example.org', VANI_V8_TOKEN='x'*48, VANI_V8_MODE='live')
    def test_v8_uses_verified_time_and_never_creates_booking(self):
        import datetime as dt
        fixed = dt.datetime(2026,12,28,8,tzinfo=care.now().tzinfo)
        with patch('care.now',return_value=fixed), patch('v8_directory.live',return_value='Booked at 12:30'):
            result=public_api.answer('v8-time','When is Doctor Sharma available?')
            self.assertIn('2026-12-28 IST',result['reply'])
            self.assertIn('09:00',result['reply'])
            self.assertNotIn('12:30',result['reply'])
            self.assertEqual(result.get('replyModel'),'vani-v8-cached')
            self.assertNotIn('booking',result)
            with patch('services.next_slot',return_value=None):
                unavailable=public_api.answer('v8-time','When is Doctor Sharma available?')
                self.assertNotIn('replyModel',unavailable)
                self.assertNotIn('09:00',unavailable['reply'])

    @patch.dict(os.environ, VANI_V8_HOST='example.org', VANI_V8_TOKEN='x'*48, VANI_V8_MODE='live')
    def test_v8_live_inputs_and_safety(self):
        with patch('v8_directory.live',return_value='The fee for Dr. Verma is 1000 rupees.') as live:
            result=public_api.answer('private-session','Doctor Verma fee')
            self.assertEqual(result.get('replyModel'),'vani-v8')
            live.assert_called_once_with('/fee',dict(name='Dr. Verma',fee=1000,lang='en'))
            result=public_api.answer('other','Doctor Verma fee, I have chest pain')
            self.assertTrue(result.get('safety'))
            self.assertEqual(live.call_count,1)

    @patch.dict(os.environ, VANI_V8_HOST='example.org', VANI_V8_TOKEN='x'*48, VANI_V8_MODE='fast')
    def test_v8_background_does_not_block_or_reuse_old_facts(self):
        cache = v8_directory.WordingCache()
        started, release = threading.Event(), threading.Event()
        def slow(path, payload):
            started.set()
            if not release.wait(4):
                return None
            return f"The fee for Dr. Sharma is {payload['fee']} rupees."
        with patch.object(v8_directory,'_wording',cache), patch.object(v8_directory,'live',side_effect=slow) as gpu:
            try:
                result = public_api.answer('one','Doctor Sharma fee')
                self.assertTrue(started.wait(1))
                self.assertTrue(cache.worker.is_alive())
                self.assertEqual(result['replyModel'],'vani-v8-cached')
                self.assertIn('800',result['reply'])
                public_api.answer('another','Doctor Sharma fee')
                with care.connect() as c:
                    c.update('doctors',{'fee':817},{'id':'D01'})
                changed = public_api.answer('one','Doctor Sharma fee')
                self.assertIn('817',changed['reply'])
                self.assertNotIn('replyModel',changed)
                gpu.assert_called_once_with('/fee',dict(lang='en',name='Dr. Sharma',fee=800))
                worker = cache.worker
            finally:
                release.set()
            worker.join(3)
            self.assertFalse(worker.is_alive())
            refreshed = public_api.answer('two','Doctor Sharma fee')
            self.assertEqual(refreshed.get('replyModel'),'vani-v8-cached')
            self.assertIn('817',refreshed['reply'])
            self.assertEqual(gpu.call_count,2)

    @patch.dict(os.environ, VANI_V8_HOST='example.org', VANI_V8_TOKEN='x'*48, VANI_V8_MODE='fast')
    def test_v8_background_rechecks_slots_and_rejects_incorrect_output(self):
        cache = v8_directory.WordingCache()
        times = [1735698600,1735700400]  # 08:00, 08:30 IST
        with patch.object(v8_directory,'_wording',cache), \
                patch.object(v8_directory,'live',return_value='Booked at 17:30') as gpu, \
                patch('services.next_slot',side_effect=[*times,None]):
            for stamp in times:
                answer = public_api.answer('caller','डॉक्टर वर्मा कब मिलेंगे?',lang='hi')
                clock = v8_directory.services.local(stamp).strftime('%H:%M')
                self.assertIn(clock,answer['reply'])
                self.assertNotIn('17:30',answer['reply'])
                self.assertNotIn('replyModel',answer)
                self.assertNotIn('booking',answer)
            no_slots = public_api.answer('caller','डॉक्टर वर्मा कब मिलेंगे?',lang='hi')
            self.assertNotIn('replyModel',no_slots)
            worker = cache.worker
            if worker:
                worker.join(2)
            self.assertEqual(gpu.call_count,2)
            for call in gpu.call_args_list:
                self.assertEqual(call.args[0], '/slots')
                self.assertEqual(set(call.args[1]), {'lang','name','times'})
                self.assertEqual(call.args[1]['lang'],'hi')
            self.assertTrue(all(text is None for text,_ in cache.entries.values()))

    def test_v8_hindi_fee(self):
        with patch('v8_directory.live',return_value=None):
            result=public_api.answer('v8-hindi','डॉक्टर शर्मा की फीस कितनी है?',lang='hi')
            self.assertIn('800',result['reply'])
            self.assertEqual(result.get('replyModel'),'vani-v8-cached')

    def test_v8_separate_connection_and_generation_deadlines(self):
        import v8_directory
        payload = dict(lang='en',name='Dr. Sharma',fee=800)
        with patch.dict(os.environ, VANI_V8_HOST='directory.example.org', VANI_V8_TOKEN='x'*48), \
                patch('v8_directory.http.client.HTTPSConnection') as https:
            connection = https.return_value
            response = connection.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"reply":"The fee for Dr. Sharma is 800 rupees."}'
            self.assertEqual(v8_directory.live('/fee',payload),'The fee for Dr. Sharma is 800 rupees.')
            https.assert_called_once_with('directory.example.org', timeout=2.5)
            connection.sock.settimeout.assert_called_once_with(15)
            self.assertEqual(connection.request.call_args.args[3]['Authorization'],'Bearer '+'x'*48)
            connection.getresponse.side_effect = TimeoutError
            self.assertIsNone(v8_directory.live('/fee',payload))
            connection.connect.side_effect = OSError
            self.assertIsNone(v8_directory.live('/fee',payload))
            self.assertEqual(connection.close.call_count,3)
            self.assertFalse(v8_directory._busy.locked())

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
        self.assertIn('Kumar', result['reply'])
        self.assertNotIn('payment', result['reply'])

    def test_short_doctor_followups_do_not_call_provider(self):
        with patch('gemini_router.route_intent', side_effect=AssertionError('Unexpected provider call')):
            first = public_api._answer('followup', 'I have cough and cold. Which doctor should I go with?')
            self.assertIn('Singh', first['reply'])
            details = public_api._answer('followup', 'Yes.')
            self.assertIn('500', details['reply'])
            self.assertIn('Next opening', details['reply'])
            another = public_api._answer('followup', 'Yes. I would like another time, please.')
            self.assertIn('Next opening', another['reply'])
            self.assertNotEqual(details['reply'], another['reply'])
            booking_reply = public_api._answer('followup', 'Yes')
            self.assertEqual(booking_reply.get('service'), 'Doctor')
            self.assertEqual(booking_reply.get('step'), 'name')

    def test_simple_booking_and_small_talk_do_not_call_provider(self):
        with patch('gemini_router.route_intent', side_effect=AssertionError('Unexpected provider call')):
            result = public_api._answer('quick', 'I want to book a appointment.')
            self.assertIn('doctor', result['reply'].lower())
            result = public_api._answer('quick', "I'm having coffee.")
            self.assertIn('doctor', result['reply'].lower())
            public_api._answer('quick', 'I have cough and cold. Which doctor should I go with?')
            result = public_api._answer('quick', 'Yes.')
            self.assertIn('500', result['reply'])
            result = public_api._answer('quick', 'Yes. I would like to another time, please.')
            self.assertIn('Next opening', result['reply'])
            import services
            with patch('services.start_doctor', wraps=services.start_doctor) as start:
                result = public_api._answer('quick', 'Yeah.')
                self.assertIsNotNone(start.call_args.kwargs.get('selected_time'))
            self.assertEqual(result.get('service'), 'Doctor')
            self.assertEqual(result.get('step'), 'name')

    def test_doctor_navigation_without_provider(self):
        with patch('gemini_router.configured', return_value=False):
            for question in ('Which doctor should I see for stomach pain?',
                             'पेट दर्द के लिए कौन सा डॉक्टर है?',
                             'pet dard ke liye kaunsa doctor hai?'):
                result = public_api._answer('navigation', question)
                self.assertEqual(result.get('topic'), 'doctors', question)
                self.assertIn('Gastroenterology', result['reply'])
                self.assertIn('Singh', result['reply'])
                self.assertNotIn('symptom', result)

    def test_broken_hand_matches_doctors_then_dates_fees_and_timings(self):
        import datetime as dt
        fixed = dt.datetime(2026, 12, 28, 7, tzinfo=care.now().tzinfo)
        with patch('care.now', return_value=fixed), patch('gemini_router.configured', return_value=False):
            reply = public_api._answer('broken-hand', 'My hand is broken')['reply']
            self.assertIn('Kumar', reply)
            self.assertNotIn('doctors are available', reply)
            reply = public_api._answer('broken-hand', 'What are the next dates and fees?')['reply']
            self.assertIn('December 2026', reply)
            self.assertIn('rupees', reply)
            self.assertNotIn(' AM', reply)
            reply = public_api._answer('broken-hand', 'What is the schedule?')['reply']
            self.assertIn('Consultation timings', reply)
            self.assertIn('IST', reply)

    def test_doctor_offer_accepts_confirmation_and_changed_date(self):
        import datetime as dt
        fixed = dt.datetime(2026, 12, 28, 7, tzinfo=care.now().tzinfo)
        with patch('care.now', return_value=fixed), patch('gemini_router.configured', return_value=False):
            reply = public_api._answer('appointment-offer', 'My hand is broken')['reply']
            self.assertIn('available doctor', reply)
            self.assertNotIn('directory lists', reply)
            reply = public_api._answer('appointment-offer', 'Mhmm')['reply']
            self.assertIn('Would you like to book an appointment on', reply)
            reply = public_api._answer('appointment-offer', '30 December 2026')['reply']
            self.assertIn('Next opening is 30 December 2026', reply)
            self.assertIn('check a different date', reply)
            result = public_api._answer('appointment-offer', 'Yes')
            self.assertEqual(result.get('service'), 'Doctor')
            self.assertEqual(result.get('step'), 'name')

    def test_multiple_matching_doctors_keep_date_fee_context(self):
        with care.connect() as c:
            c.insert('doctors', dict(id='ORTHO2', name='Kapoor', specialty='Orthopedics',
                                    weekdays='0123456', start=9, end=14, fee=900))
        reply = public_api._answer('multiple-ortho', 'My hand is broken')['reply']
        self.assertIn('Kumar', reply)
        self.assertIn('Kapoor', reply)
        reply = public_api._answer('multiple-ortho', 'dates and fees')['reply']
        self.assertIn('Kumar', reply)
        self.assertIn('Kapoor', reply)
        self.assertIn('900', reply)

    def test_named_doctor_dates_use_calendar_dates(self):
        reply = public_api._answer('named-dates', 'What are doctor Kumar dates and fees?')['reply']
        self.assertIn('Kumar', reply)
        self.assertIn('Next opening', reply)
        self.assertNotIn('Mon,', reply)

    def test_specialty_comes_from_directory_not_doctor_id(self):
        with care.connect() as c:
            c.insert('doctors', dict(id='CUSTOM', name='Kapoor', specialty='Gastroenterologist',
                                    weekdays='01234', start=9, end=14, fee=900))
        result = public_api._answer('navigation', 'Which doctor handles stomach pain?')
        self.assertIn('Kapoor', result['reply'])
        self.assertNotIn('Singh', result['reply'])

    def test_named_doctor_and_other_specialties(self):
        for question, expected in (
                ('What does doctor Sharma specialize in?', 'Cardiologist'),
                ('डॉक्टर शर्मा किस चीज के लिए हैं?', 'Cardiologist'),
                ('Which doctor handles bone pain?', 'Kumar'),
                ('Which doctor sees children?', 'Gupta')):
            self.assertIn(expected, public_api._answer('navigation', question)['reply'])

    def test_general_doctor_help_gives_only_count_and_needs_question(self):
        import doctor_navigation
        self.assertIsNone(doctor_navigation.answer('कौन सा अस्पताल है'))
        for question in ('Help me meet a doctor', 'डॉक्टर से मिलने में मदद करो',
                         'doctor se milne mein madad karo', 'How many doctors are available?'):
            reply = public_api._answer('count', question)['reply']
            self.assertIn('5', reply)
            for name in ('Sharma', 'Singh', 'Verma', 'Gupta', 'Kumar'):
                self.assertNotIn(name, reply)
            self.assertTrue(reply.endswith('?'))
        with care.connect() as c:
            c.update('doctors', {'weekdays': ''}, {})
        reply = public_api._answer('count', 'Help me meet a doctor')['reply']
        self.assertIn('0 doctors', reply)

    def test_named_availability_then_book_it_starts_selected_appointment(self):
        with patch('conversation_context.interpret', return_value=None):
            reply = public_api._answer('selected', 'Is doctor Sharma available?')
            self.assertIn('Sharma is available', reply['reply'])
            result = public_api._answer('selected', 'Then book him')
        self.assertEqual(result.get('service'), 'Doctor')
        self.assertEqual(result.get('step'), 'time')
        with care.connect() as c:
            import json
            state = json.loads(c.select('booking_calls', ['state'], {'session': 'selected'}).fetchone()[0])
        self.assertEqual(state['resource'], 'D01')
        self.assertNotIn('booking', result)

    def test_conditional_named_booking_does_not_become_information_lookup(self):
        with patch('conversation_context.interpret', return_value=None):
            result = public_api._answer('conditional', 'If doctor Sharma is available, book him')
        self.assertEqual(result.get('step'), 'time')
        self.assertIn('Sharma', result['reply'])

    def test_selected_doctor_is_isolated_between_sessions(self):
        import doctor_navigation
        public_api._answer('first', 'Is doctor Sharma available?')
        with care.connect() as c:
            self.assertIsNone(doctor_navigation.booking_query('other', 'Book him', c))
            self.assertIsNone(doctor_navigation.booking_query('first', 'Do not book him', c))

    def test_hindi_availability_then_booking(self):
        with patch('conversation_context.interpret', return_value=None):
            reply = public_api._answer('hindi-select', 'डॉक्टर शर्मा उपलब्ध हैं?', lang='hi')
            self.assertIn('उपलब्ध हैं', reply['reply'])
            result = public_api._answer('hindi-select', 'तो उनको बुक कर दो', lang='hi')
        self.assertEqual(result.get('service'), 'Doctor')
        self.assertEqual(result.get('step'), 'time')

    def test_selected_doctor_is_preserved_in_email_form(self):
        import booking_forms
        with patch('conversation_context.interpret', return_value=None), \
                patch('payment_email.configured', return_value=True):
            public_api._answer('email-select', 'Is doctor Sharma available?')
            result = public_api._answer('email-select', 'Book him')
        self.assertEqual(result.get('step'), 'form-email')
        self.assertEqual(result.get('service'), 'Doctor')
        self.assertEqual(booking_forms._VOICE_SESSIONS['email-select']['prefill']['doctor'], 'D01')
        booking_forms.clear('email-select')

    def test_availability_count_respects_requested_time_and_booked_slots(self):
        import datetime as dt
        fixed = dt.datetime(2026, 12, 28, 7, tzinfo=care.now().tzinfo)
        with patch('care.now', return_value=fixed):
            result = public_api._answer('at-time', 'How many doctors are available today at 10 AM?')
            self.assertIn('3 doctors', result['reply'])
            with care.connect() as c:
                c.insert('appointments', dict(id='BUSY', patient='Test', doctor='D01',
                         date='2026-12-28', time='10:00', status='Confirmed'))
            result = public_api._answer('at-time', 'How many doctors are available today at 10 AM?')
            self.assertIn('2 doctors', result['reply'])
            result = public_api._answer('at-time', 'Is doctor Sharma available today at 10 AM?')
            self.assertIn('No appointment opening', result['reply'])

    def test_navigation_does_not_replace_emergency_or_booking(self):
        import doctor_navigation
        self.assertIsNone(doctor_navigation.answer('Book a doctor for stomach pain'))
        result = public_api._answer('navigation', 'Which doctor for chest pain and difficulty breathing?')
        self.assertTrue(result.get('safety') or result.get('handoff'))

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
