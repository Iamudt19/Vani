"""Offline reminder scheduling, persistence, patient actions and HTTP contracts."""
import concurrent.futures
import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'server/voice'))
import booking
import care
import reminders
import services


class RemindersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {'VANI_STORAGE': 'sqlite'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.enterContext(patch('checkout.enabled', return_value=False))
        self.enterContext(patch('payment_email.configured', return_value=False))
        self.old_db = care.db
        self.addCleanup(setattr, care, 'db', self.old_db)
        care.db = Path(self.tmp.name)/'reminders.sqlite'
        self.clock = dt.datetime(2030, 1, 7, 8, tzinfo=ZoneInfo('Asia/Kolkata'))
        self.clock_patch = patch.object(care, 'now', side_effect=lambda: self.clock)
        self.clock_patch.start()
        self.addCleanup(self.clock_patch.stop)
        care.setup(); booking.setup(); booking.setup()
        self.mailbox = str(uuid.uuid4())
        self.start = int((self.clock+dt.timedelta(hours=26)).timestamp())
        with care.connect() as c:
            c.insert('appointments', dict(id='A99', patient='Fictional Patient', doctor='D03',
                     date='2030-01-08', time='10:00', status='Confirmed'))
            c.insert('appointment_contacts', dict(id='A99', mobile='9876543210', fee=500))
        reminders.subscribe(self.mailbox, 'A99')

    def advance(self, hours):
        self.clock += dt.timedelta(hours=hours)

    def due(self):
        self.advance(3)
        return reminders.inbox(self.mailbox)['items'][0]

    def test_due_windows_idempotency_persistence_and_confirmation(self):
        self.assertEqual(reminders.inbox(self.mailbox)['items'], [])
        first = self.due()
        self.assertEqual(first['lead'], 86400)
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            list(pool.map(reminders.inbox, [self.mailbox]*8))
        with care.connect() as c:
            self.assertEqual(c.select('appointment_reminders', ['count(*)']).fetchone()[0], 1)
        self.advance(21)
        second = reminders.inbox(self.mailbox)['items'][0]
        self.assertEqual(second['lead'], 7200)
        self.assertNotEqual(first['id'], second['id'])
        reminders.respond(self.mailbox, second['id'], 'confirm')
        reminders.respond(self.mailbox, second['id'], 'confirm')
        booking.setup()  # Schema setup / reopening must preserve responses.
        self.assertEqual(reminders.inbox(self.mailbox)['items'][0]['response'], 'Confirmed')
        with care.connect() as c:
            self.assertEqual(reminders.attendance(c, 'A99', self.start), 'Attending')
            self.assertEqual(services.existing(c, 'A99')['original'], self.start)
            self.assertEqual({r[0] for r in c.select('appointment_reminders', ['response'])}, {'Confirmed'})

    def test_confirmation_suppresses_later_reminder(self):
        item = self.due()
        reminders.respond(self.mailbox, item['id'], 'confirm')
        self.advance(21)
        self.assertEqual(reminders.inbox(self.mailbox)['items'][0]['id'], item['id'])

    def test_mailbox_isolation_and_invalid_inputs(self):
        item = self.due()
        other = str(uuid.uuid4())
        self.assertEqual(reminders.inbox(other)['items'], [])
        for action in ('confirm', 'cancel', 'reschedule'):
            with self.assertRaisesRegex(ValueError, 'not found'):
                reminders.respond(other, item['id'], action, '2030-01-08T11:00')
        for value in (None, '', [], 'not-a-mailbox'):
            with self.assertRaises(ValueError):
                reminders.inbox(value)
        with self.assertRaises(ValueError):
            reminders.respond(self.mailbox, item['id'], 'unknown')

    def test_reschedule_conflict_keeps_original_and_old_buttons_expire(self):
        item = self.due()
        with care.connect() as c:
            c.insert('appointments', dict(id='A98', patient='Other Patient', doctor='D03',
                     date='2030-01-08', time='11:00', status='Confirmed'))
        for value in ('2030-01-08T11:00', '2030-01-08T11:15', '2030-01-07T09:00', 'invalid', None):
            with self.assertRaises(ValueError):
                reminders.respond(self.mailbox, item['id'], 'reschedule', value)
            with care.connect() as c:
                self.assertEqual(services.existing(c, 'A99')['original'], self.start)
        reminders.respond(self.mailbox, item['id'], 'reschedule', '2030-01-08T11:30')
        for action in ('confirm', 'cancel', 'reschedule'):
            with self.assertRaisesRegex(ValueError, 'changed'):
                reminders.respond(self.mailbox, item['id'], action, '2030-01-08T12:00')
        self.assertEqual(reminders.inbox(self.mailbox)['items'], [])
        self.advance(1)  # The new slot enters its own 24-hour reminder window.
        new = reminders.inbox(self.mailbox)['items'][0]
        self.assertNotEqual(new['id'], item['id'])
        self.assertEqual(new['response'], 'Pending')
        with care.connect() as c:
            self.assertEqual(services.local(services.existing(c, 'A99')['original']).hour, 11)
            self.assertEqual(c.select('appointment_reminders', ['response'], {'id': item['id']}).fetchone()[0], 'Rescheduled')

    def test_cancel_releases_slot_and_hides_stale_reminders(self):
        item = self.due()
        reminders.respond(self.mailbox, item['id'], 'cancel')
        self.assertEqual(reminders.inbox(self.mailbox)['items'], [])
        with care.connect() as c:
            self.assertIsNone(services.existing(c, 'A99'))
            move = dict(service='Doctor', resource='D03')
            self.assertTrue(services.available(c, move, self.start))
        with self.assertRaisesRegex(ValueError, 'changed'):
            reminders.respond(self.mailbox, item['id'], 'confirm')

    def test_external_staff_changes_and_started_appointments(self):
        item = self.due()
        self.assertIn('moved', booking.staff('Reschedule', 'A99', '2030-01-09T10:00'))
        self.assertEqual(reminders.inbox(self.mailbox)['items'], [])
        with self.assertRaises(ValueError):
            reminders.respond(self.mailbox, item['id'], 'cancel')
        self.advance(47)
        self.assertEqual(reminders.inbox(self.mailbox)['items'], [])

    def test_late_booking_skips_obsolete_window_and_lab_actions(self):
        self.advance(25)
        item = reminders.inbox(self.mailbox)['items'][0]
        self.assertEqual(item['lead'], 7200)
        with care.connect() as c:
            c.insert('labs', dict(id='LAB-999', test='CBC', department='Pathology Lab',
                     patient='Fictional Patient', mobile='9876543210',
                     start=int(self.clock.timestamp())+3600, fee=300, status='Confirmed'))
        reminders.subscribe(self.mailbox, 'LAB-999')
        lab = next(r for r in reminders.inbox(self.mailbox)['items'] if r['service'] == 'Lab')
        reminders.respond(self.mailbox, lab['id'], 'reschedule', '2030-01-09T10:00')
        reminders.send_now('LAB-999')
        lab = next(r for r in reminders.inbox(self.mailbox)['items'] if r['service'] == 'Lab')
        reminders.respond(self.mailbox, lab['id'], 'confirm')
        reminders.respond(self.mailbox, lab['id'], 'cancel')
        with care.connect() as c:
            self.assertIsNone(services.existing(c, 'LAB-999'))

    def test_manual_reminder_and_reception_response(self):
        self.assertIn('No patient inbox', reminders.send_now('A01'))
        self.assertIn('Caller Phone', reminders.send_now('A99'))
        reminders.send_now('A99')
        item = reminders.inbox(self.mailbox)['items'][0]
        self.assertEqual(item['lead'], 0)
        reminders.respond(self.mailbox, item['id'], 'confirm')
        with care.connect() as c:
            schedule = list(services.events(c, int(self.clock.timestamp())))
            reminders.reception(c, schedule)
            self.assertEqual(next(v['reminder'] for v in schedule if v['id']=='A99'), 'Attending')
            self.assertEqual(c.select('appointment_reminders', ['count(*)']).fetchone()[0], 1)

    def test_http_verified_booking_grants_inbox_and_actions_work(self):
        # Execute the real request handler against in-memory sockets. Speech and
        # dotenv are stubbed so this never loads models, secrets or live data.
        spec = importlib.util.spec_from_file_location('reminders_http_test', ROOT/'server/voice/careplus_app.py')
        app = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'kokoro_onnx': SimpleNamespace(Kokoro=Mock())}), \
             patch('dotenv.load_dotenv'), patch.dict(os.environ, {'VANI_DB': str(care.db)}):
            spec.loader.exec_module(app)

        def post(path, data):
            body = json.dumps(data).encode()
            raw = f'POST {path} HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n'.encode()+body
            output = io.BytesIO()
            sock = SimpleNamespace(makefile=lambda *args: io.BytesIO(raw), sendall=output.write)
            with patch.object(app.Handler, 'log_message'):
                app.Handler(sock, ('127.0.0.1', 0), None)
            headers, body = output.getvalue().split(b'\r\n\r\n', 1)
            return int(headers.split()[1]), json.loads(body)

        new_mailbox = str(uuid.uuid4())
        def ask(text):
            status, result = post('/api/ask', dict(session='verified-browser', question=text,
                                  lang='en', sms=False, reminderMailbox=new_mailbox))
            self.assertEqual(status, 200)
            return result

        for text in ('Book an appointment with general physician', 'yes', 'Demo Patient'):
            ask(text)
        code = ask('9876543210')['otp']
        ask(code)
        self.assertEqual(reminders.inbox(new_mailbox)['items'], [])
        reference = ask('confirm')['booking']
        self.assertEqual(post('/api/staff', dict(action='Send reminder', id=reference))[0], 200)
        status, result = post('/api/reminders', dict(mailbox=new_mailbox))
        self.assertEqual(status, 200)
        self.assertEqual(len(result['items']), 1)
        item = result['items'][0]
        self.assertEqual(post('/api/reminders/respond', dict(mailbox=str(uuid.uuid4()), id=item['id'], action='cancel'))[0], 400)
        self.assertEqual(post('/api/reminders/respond', dict(mailbox=new_mailbox, id=item['id'], action='confirm'))[0], 200)
        status, result = post('/api/reminders/respond', dict(mailbox=new_mailbox, id=item['id'], action='cancel'))
        self.assertEqual(status, 200)
        self.assertIn('cancelled', result['message'])
        self.assertEqual(post('/api/reminders', dict(mailbox=[]))[0], 400)


if __name__ == '__main__':
    unittest.main(verbosity=2)
