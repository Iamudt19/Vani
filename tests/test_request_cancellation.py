"""Session-owned cancellation, confirmed-booking boundaries and short replies."""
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
import booking_forms
import care
import desk
import email_lookup
import payment_email
import public_api
import reply_policy
import request_control


class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {'VANI_STORAGE': 'sqlite', 'VANI_DEMO_MODE': 'true',
                                     'GEMINI_API_KEY': '', 'GMAIL_ADDRESS': '',
                                     'GMAIL_APP_PASSWORD': '', 'VANI_OLLAMA_ENABLED': 'false',
                                     'RENDER': 'true'})
        env.start()
        self.addCleanup(env.stop)
        db = patch.object(care, 'db', Path(self.tmp.name) / 'test.sqlite')
        db.start()
        self.addCleanup(db.stop)
        care.setup()
        booking.setup()
        desk.setup()
        self.sid = 'cancellation-test'
        self.other = 'other-patient'
        self.addCleanup(booking_forms.clear, self.sid)
        self.addCleanup(email_lookup.clear, self.sid)
        self.addCleanup(payment_email.clear, desk.token(self.sid))

    def draft(self, step='name', sid=None):
        sid = sid or self.sid
        with care.connect() as c:
            c.insert('booking_calls', {'session': sid,
                'state': json.dumps({'step': step, 'service': 'Bed'}),
                'expires': booking.stamp() + 600})
            c.insert('bookings', {'id': 'VAN-' + sid, 'bed': 'B04',
                'arrival': booking.stamp(), 'departure': booking.stamp() + 86400,
                'status': 'On Hold', 'expires': booking.stamp() + 600, 'session': sid})

    def test_cancel_at_every_booking_stage_without_calling_model(self):
        for step in ('type', 'arrival', 'days', 'name', 'age', 'mobile', 'otp', 'confirm', 'email', 'checkout'):
            with self.subTest(step=step):
                self.draft(step)
                with patch('conversation_context.interpret', side_effect=AssertionError('Model should not run')):
                    result = public_api.answer(self.sid, 'Please cancel this request')
                self.assertTrue(result['cancelled'])
                self.assertEqual(result['step'], '')
                self.assertEqual(result['holdUntil'], 0)
                with care.connect() as c:
                    self.assertFalse(c.select('booking_calls', ['1'], {'session': self.sid}).fetchone())
                    status = c.select('bookings', ['status'], {'session': self.sid}).fetchone()[0]
                    self.assertEqual(status, 'Cancelled')
                    c.delete('bookings', {'session': self.sid})

    def test_form_cancel_cannot_be_swallowed_by_payment_handler(self):
        with booking_forms._LOCK:
            booking_forms._VOICE_SESSIONS[self.sid] = {'step': 'form-email', 'expires': time.monotonic() + 600}
        with patch('payment_email.route', side_effect=AssertionError('Payment must not swallow cancellation')):
            result = public_api.answer(self.sid, 'cancel it')
        self.assertTrue(result['cancelled'])
        self.assertFalse(booking_forms.is_active(self.sid))

    def test_model_understood_cancellation_uses_same_action(self):
        self.draft('type')
        with patch('conversation_context.interpret', return_value={
                'intent': 'cancel', 'action': 'cancel', 'normalized_query': 'cancel'}):
            result = public_api.answer(self.sid, 'I changed my mind, leave it')
        self.assertTrue(result['cancelled'])

    def test_other_session_and_confirmed_booking_are_preserved(self):
        self.draft(sid=self.other)
        with care.connect() as c:
            c.insert('bookings', {'id': 'VAN-999', 'bed': 'B05',
                'arrival': booking.stamp(), 'departure': booking.stamp() + 86400,
                'status': 'Reserved', 'session': self.sid})
        result = request_control.cancel_request(self.sid, 'cancel it')
        self.assertNotIn('cancelled', result)
        self.assertIn('booking ID', result['reply'])
        with care.connect() as c:
            self.assertEqual(c.select('bookings', ['status'], {'id': 'VAN-999'}).fetchone()[0], 'Reserved')
            self.assertEqual(c.select('bookings', ['status'], {'session': self.other}).fetchone()[0], 'On Hold')

    def test_payment_email_cancellation_is_not_a_booking_cancellation(self):
        with payment_email.lock:
            payment_email.pending[desk.token(self.sid)] = ('A999', None, time.monotonic() + 600)
        result = request_control.cancel_request(self.sid, 'cancel it')
        self.assertIn('booking is unchanged', result['reply'])

    def test_negated_and_policy_questions_do_not_cancel(self):
        self.draft()
        for text in ("Don't cancel it", 'What is your cancellation policy?', 'Can I cancel later?',
                     'Cancel VAN-123', 'Stop the pain', 'I do not want to cancel'):
            with self.subTest(text=text):
                self.assertIsNone(request_control.cancel_request(self.sid, text))
                self.assertIsNone(request_control.cancel_request(self.sid, text, interpreted=True))
        with care.connect() as c:
            self.assertTrue(c.select('booking_calls', ['1'], {'session': self.sid}).fetchone())

    def test_database_failure_does_not_claim_success_or_clear_form(self):
        self.draft()
        with booking_forms._LOCK:
            booking_forms._VOICE_SESSIONS[self.sid] = {'step': 'form-email', 'expires': time.monotonic() + 600}
        with patch('booking.cancel', side_effect=RuntimeError('write failed')):
            result = request_control.cancel_request(self.sid, 'cancel it')
        self.assertTrue(result['cancellationFailed'])
        self.assertNotIn('cancelled', result)
        self.assertTrue(booking_forms.is_active(self.sid))
        with care.connect() as c:
            self.assertTrue(c.select('booking_calls', ['1'], {'session': self.sid}).fetchone())

    def test_verified_single_booking_requires_confirmation(self):
        with email_lookup._lock:
            email_lookup._sessions[self.sid] = {'step': 'verified', 'channel': 'email',
                'contact': 'patient@example.test', 'expires': int(time.time()) + 600}
        item = {'reference': 'A999', 'status': 'Confirmed'}
        with patch('email_lookup._fetch_for_verified', return_value=[item]), \
                patch('services.apply', side_effect=AssertionError('Must ask before cancelling')):
            result = request_control.cancel_request(self.sid, 'cancel it')
        self.assertEqual(result['step'], 'lookup-confirm')
        self.assertIn('A999', result['reply'])

    def test_verified_cancellation_changes_database_only_after_confirmation(self):
        with email_lookup._lock:
            email_lookup._sessions[self.sid] = {'step': 'verified', 'channel': 'email',
                'contact': 'patient@example.test', 'expires': int(time.time()) + 600}
        item = {'reference': 'A01', 'status': 'Confirmed'}
        with patch('email_lookup._fetch_for_verified', return_value=[item]):
            first = request_control.cancel_request(self.sid, 'cancel it')
            self.assertEqual(first['step'], 'lookup-confirm')
            with care.connect() as c:
                self.assertEqual(c.select('appointments', ['status'], {'id': 'A01'}).fetchone()[0], 'Confirmed')
            final = email_lookup.route(self.sid, 'yes')
        self.assertIn('has been cancelled', final['reply'])
        with care.connect() as c:
            self.assertEqual(c.select('appointments', ['status'], {'id': 'A01'}).fetchone()[0], 'Cancelled')

    def test_short_default_preserves_safety_and_full_reviews(self):
        result = public_api.contextual_reply
        with patch('conversation_context.interpret', return_value={
                'intent': 'symptom', 'normalized_query': 'my leg hurts'}):
            reply = result(self.sid, 'my leg hurts')['reply']
        self.assertLessEqual(len(reply.split()), 24)
        self.assertEqual(reply.count('?'), 1)
        safety = {'reply': 'Call emergency services now. Do not wait for an appointment.', 'safety': True}
        self.assertEqual(reply_policy.apply(safety), safety)
        review = {'reply': 'Review: tomorrow at 10 AM, ₹500. Say confirm or cancel.', 'step': 'confirm'}
        self.assertEqual(reply_policy.apply(review), review)
        self.assertIn('doctor visit', booking.result(
            'I cannot diagnose symptoms or recommend treatment. Reception can help arrange a general physician visit. Would you like to book a doctor?')['reply'])


if __name__ == '__main__':
    unittest.main()
