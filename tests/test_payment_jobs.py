"""Payment/outbox regressions using disposable SQLite and mocked providers."""
import datetime as dt
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'server'/'voice'))
import booking
import care
import checkout
import desk
import durable_jobs
import notifications


class PaymentJobsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.previous_db = care.db
        care.db = Path(self.tmp.name)/'payments.sqlite'
        self.env = patch.dict(os.environ, VANI_STORAGE='sqlite', RAZORPAY_MODE='test',
            RAZORPAY_KEY_ID='rzp_test_fixture', RAZORPAY_KEY_SECRET='fixture',
            RAZORPAY_WEBHOOK_SECRET='webhook-fixture', GMAIL_ADDRESS='sender@example.org',
            GMAIL_APP_PASSWORD='fixture')
        self.env.start()
        care.setup()
        booking.setup()
        desk.setup()
        self.owner = desk.token('fictional-session')
        self.reference = 'A900'
        tomorrow = care.now().date()+dt.timedelta(days=1)
        with care.connect() as c:
            doctor = c.select('doctors', ['id'], limit=1).fetchone()[0]
            c.insert('appointments', dict(id=self.reference, patient='Fictional Person',
                doctor=doctor, date=str(tomorrow), time='10:00', status='Confirmed'))
            c.insert('appointment_contacts', dict(id=self.reference, mobile='9876543210', fee=700))
            checkout.prepare(c, self.owner, self.reference,
                             checkout.services.existing(c, self.reference), {})

    def tearDown(self):
        care.db = self.previous_db
        self.env.stop()
        self.tmp.cleanup()

    def payment(self):
        with care.connect(readonly=True) as c:
            return checkout.get(c, self.reference, self.owner)

    def set_payment(self, **values):
        care.transact(lambda c: c.update('desk_payments', values, {'reference': self.reference}), guards=[])

    def event(self, name='payment.captured', **entity):
        raw = json.dumps(dict(event=name, payload={'payment': {'entity':
            dict(id='pay_fixture', order_id='order_fixture', **entity)}})).encode()
        signature = hmac.new(b'webhook-fixture', raw, hashlib.sha256).hexdigest()
        return raw, signature

    def captured(self):
        return dict(id='pay_fixture', order_id='order_fixture', amount=50000,
                    currency='INR', status='captured', captured=True)

    def test_raw_signature_rejects_tampering_before_json(self):
        raw, signature = self.event()
        with self.assertRaises(PermissionError):
            checkout.webhook(raw+b' ', signature)
        with self.assertRaises(PermissionError):
            checkout.webhook(b'not json', 'invalid')
        with care.connect(readonly=True) as c:
            self.assertEqual(c.select('durable_jobs', ['count(*)']).fetchone()[0], 0)

    def test_webhook_disabled_without_separate_secret(self):
        with patch.dict(os.environ, RAZORPAY_WEBHOOK_SECRET=''):
            with self.assertRaises(checkout.RazorpayAuthError):
                checkout.webhook(*self.event())

    def test_webhook_queues_without_provider_or_smtp_calls(self):
        with patch.object(checkout, 'client') as provider, patch('payment_email.transmit') as smtp:
            self.assertTrue(checkout.webhook(*self.event())['accepted'])
            provider.assert_not_called()
            smtp.assert_not_called()

    def test_duplicate_events_finalize_once_and_schedule_one_receipt(self):
        self.set_payment(order_id='order_fixture', notify_email='fictional@example.org')
        raw, signature = self.event()
        checkout.webhook(raw, signature, 'untrusted-header-one')
        checkout.webhook(raw, signature, 'untrusted-header-two')
        api = MagicMock()
        api.payment.fetch.return_value = self.captured()
        api.order.payments.return_value = {'items': [self.captured()]}
        with patch.object(checkout, 'client', return_value=api), patch('payment_email.transmit') as smtp:
            durable_jobs.run_once()
            checkout.webhook(raw, signature)
            durable_jobs.run_once()
            self.assertEqual(smtp.call_count, 1)
        with care.connect(readonly=True) as c:
            self.assertEqual(c.select('appointments', ['count(*)'], {'id': self.reference}).fetchone()[0], 1)
            self.assertEqual(c.select('durable_jobs', ['count(*)'], {'kind': 'payment_event'}).fetchone()[0], 1)
        self.assertTrue(checkout.status(self.payment())['paid'])

    def test_authorized_or_wrong_amount_never_mark_paid(self):
        self.set_payment(order_id='order_fixture')
        api = MagicMock()
        api.payment.fetch.return_value = dict(self.captured(), status='authorized', captured=False)
        with patch.object(checkout, 'client', return_value=api):
            self.assertFalse(checkout.reconcile(self.payment(), 'pay_fixture')['paid'])
            api.payment.fetch.return_value = dict(self.captured(), amount=1)
            with self.assertRaises(ValueError):
                checkout.reconcile(self.payment(), 'pay_fixture')
        self.assertEqual(self.payment()['state'], 'Pending')

    def test_failed_then_captured_and_stale_failure_preserve_paid(self):
        self.set_payment(order_id='order_fixture')
        api = MagicMock()
        data = dict(event='payment.failed', payment_id='pay_fixture', order_id='order_fixture')
        api.payment.fetch.return_value = dict(self.captured(), status='failed', captured=False)
        with patch.object(checkout, 'client', return_value=api):
            checkout.process_event(data)
            self.assertEqual(self.payment()['booking_state'], 'payment_failed')
            self.assertFalse(checkout.status(self.payment())['paid'])
            api.payment.fetch.return_value = self.captured()
            checkout.process_event(dict(data, event='payment.captured'))
            checkout.process_event(data)
        self.assertTrue(checkout.status(self.payment())['paid'])

    def test_counter_is_explicitly_unpaid(self):
        result = checkout.request(self.owner, dict(action='counter', reference=self.reference))
        self.assertFalse(result['paid'])
        self.assertEqual(result['booking_state'], 'pay_at_counter')
        self.assertEqual(self.payment()['state'], 'Pending')
        self.assertIsNone(self.payment()['payment_id'])

    def test_counter_confirmation_uses_saved_contact_once_and_remains_unpaid(self):
        self.set_payment(preference='Reception', notify_email='fictional@example.org')
        with patch('payment_email.transmit') as smtp:
            notifications.poll()
            notifications.poll()
            self.assertEqual(smtp.call_count, 1)
            msg = smtp.call_args.args[0]
            self.assertEqual(msg['To'], 'fictional@example.org')
            body = msg.get_content()
            self.assertIn(self.reference, body)
            self.assertIn('Service: Doctor', body)
            self.assertIn('Scheduled:', body)
            self.assertIn('IST', body)
            self.assertIn('Payment: unpaid', body)
        self.assertFalse(checkout.status(self.payment())['paid'])
        self.assertEqual(self.payment()['state'], 'Pending')
        self.assertIsNone(self.payment()['payment_id'])

    def test_counter_without_saved_email_does_not_queue_confirmation(self):
        with patch('payment_email.transmit') as smtp:
            notifications.poll()
            smtp.assert_not_called()
        with care.connect(readonly=True) as c:
            self.assertEqual(c.select('durable_jobs', ['count(*)'], {'kind': 'notification'}).fetchone()[0], 0)

    def test_cancelled_counter_booking_does_not_send_queued_confirmation(self):
        self.set_payment(preference='Reception', notify_email='fictional@example.org')
        ids = care.transact(notifications.enqueue_due, guards=[])
        care.transact(lambda c: c.update('appointments', {'status': 'Cancelled'}, {'id': self.reference}))
        with patch('payment_email.transmit') as smtp:
            for identity in ids:
                durable_jobs.run_specific(identity)
            smtp.assert_not_called()

    def test_expiry_releases_slot_and_late_payment_requires_review(self):
        self.set_payment(order_id='order_fixture', booking_state='awaiting_payment', hold_until=int(time.time())-1)
        self.assertTrue(checkout.expire_hold(self.reference))
        with care.connect(readonly=True) as c:
            self.assertIsNone(checkout.services.existing(c, self.reference))
        api = MagicMock()
        api.payment.fetch.return_value = self.captured()
        with patch.object(checkout, 'client', return_value=api):
            result = checkout.reconcile(self.payment(), 'pay_fixture')
        self.assertFalse(result['paid'])
        self.assertEqual(result['booking_state'], 'payment_review')
        with care.connect(readonly=True) as c:
            self.assertEqual(c.select('appointments', ['status'], {'id': self.reference}).fetchone()[0], 'Cancelled')

    def test_provider_timeout_is_not_blindly_retried(self):
        with patch.object(checkout, 'create_razorpay_order', side_effect=TimeoutError) as create:
            with self.assertRaises(TimeoutError):
                checkout.request(self.owner, dict(action='order', reference=self.reference))
            with self.assertRaises(ValueError):
                checkout.request(self.owner, dict(action='order', reference=self.reference))
            self.assertEqual(create.call_count, 1)
        self.assertEqual(self.payment()['last_error'], 'provider_outcome_unknown')

    def test_near_term_hosted_link_offers_counter_without_provider_call(self):
        with care.connect(readonly=True) as c:
            active = checkout.services.existing(c, self.reference)
        active['original'] = int(time.time())+600
        with patch.object(checkout.services, 'existing', return_value=active), patch.object(checkout, 'client') as api:
            with self.assertRaisesRegex(ValueError, 'pay at reception'):
                checkout.request(self.owner, dict(action='link', reference=self.reference))
            api.assert_not_called()
        self.assertIsNone(self.payment()['provider_request'])
        self.assertEqual(self.payment()['booking_state'], 'pay_at_counter')

    def test_order_hold_expires_before_service_start(self):
        with care.connect(readonly=True) as c:
            active = checkout.services.existing(c, self.reference)
        active['original'] = int(time.time())+900
        with patch.object(checkout.services, 'existing', return_value=active), patch.object(
                checkout, 'create_razorpay_order', return_value=dict(order_id='order_fixture', amount=50000, currency='INR')):
            result = checkout.request(self.owner, dict(action='order', reference=self.reference))
        self.assertLessEqual(result['hold_until'], active['original']-60)
        self.assertGreater(result['hold_until'], int(time.time()))

    def test_notification_failure_retries_after_restart(self):
        self.set_payment(state='Test paid', payment_id='pay_fixture', paid_at=123,
                         notify_email='fictional@example.org')
        with patch('payment_email.transmit', side_effect=TimeoutError):
            notifications.poll()
        self.assertEqual(self.payment()['receipt'], 'failed')
        with care.connect() as c:
            c.update('durable_jobs', {'run_at': 0}, {'kind': 'notification'})
        with patch('payment_email.transmit') as smtp:
            notifications.poll()
            notifications.poll()
            self.assertEqual(smtp.call_count, 1)
        self.assertEqual(self.payment()['receipt'], 'sent')

    def test_lease_recovery_rejects_stale_worker_ack(self):
        care.transact(lambda c: durable_jobs.enqueue(c, 'reminders', 'lease', {}, 100), guards=[])
        first = durable_jobs.claim(now=100)
        self.assertIsNone(durable_jobs.claim(now=219))
        recovered = durable_jobs.claim(now=221)
        self.assertEqual(first['id'], recovered['id'])
        self.assertEqual(durable_jobs.finish(first, now=222), 0)
        self.assertEqual(durable_jobs.finish(recovered, now=222), 1)

    def test_two_workers_cannot_claim_same_job(self):
        care.transact(lambda c: durable_jobs.enqueue(c, 'reminders', 'concurrent', {}), guards=[])
        ready = threading.Barrier(2)
        claims = []
        def worker():
            ready.wait()
            claims.append(durable_jobs.claim())
        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(job is not None for job in claims), 1)

    def test_duplicate_explicit_delivery_requests_queue_one_job(self):
        self.set_payment(link_id='plink_fixture', link_url='https://rzp.io/example')
        def queue(c):
            return notifications.queue_link(c, self.reference, self.owner, 'Email', 'fictional@example.org')
        first = care.transact(queue, guards=[])
        second = care.transact(queue, guards=[])
        self.assertEqual(first, second)
        with care.connect(readonly=True) as c:
            self.assertEqual(c.select('durable_jobs', ['count(*)'], {'kind': 'notification'}).fetchone()[0], 1)

    def test_expired_checkout_is_not_returned_as_an_active_hold(self):
        self.set_payment(order_id='order_fixture', booking_state='awaiting_payment', hold_until=int(time.time())-1)
        with patch.object(checkout, 'create_razorpay_order') as create:
            with self.assertRaises(ValueError):
                checkout.request(self.owner, dict(action='order', reference=self.reference))
            create.assert_not_called()
        self.assertEqual(self.payment()['booking_state'], 'expired')

    def test_refund_review_cannot_be_undone_by_stale_capture(self):
        self.set_payment(state='Test paid', payment_id='pay_fixture', paid_at=123,
                         order_id='order_fixture')
        api = MagicMock()
        api.payment.fetch.return_value = dict(self.captured(), amount_refunded=50000)
        data = dict(payment_id='pay_fixture', order_id='order_fixture', event='refund.processed')
        with patch.object(checkout, 'client', return_value=api):
            checkout.process_event(data)
            api.payment.fetch.return_value = self.captured()
            checkout.process_event(dict(data, event='payment.captured'))
        self.assertEqual(self.payment()['state'], 'Review refund')
        self.assertFalse(checkout.status(self.payment())['paid'])

    def test_refund_before_capture_is_still_manual_review(self):
        self.set_payment(order_id='order_fixture')
        api = MagicMock()
        api.payment.fetch.return_value = dict(self.captured(), amount_refunded=50000)
        with patch.object(checkout, 'client', return_value=api):
            checkout.process_event(dict(payment_id='pay_fixture', order_id='order_fixture', event='refund.processed'))
        self.assertEqual(self.payment()['state'], 'Review refund')
        self.assertFalse(checkout.status(self.payment())['paid'])


if __name__ == '__main__':
    unittest.main()
