"""Offline transaction regression checks. Never connect to the application DB."""
import concurrent.futures
from contextlib import closing
import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server' / 'voice'))
import care
import front_call
import storage


class LabelledError(Exception):
    def __init__(self, label):
        self.label = label

    def has_error_label(self, label):
        return label == self.label


def fake_database():
    db = MagicMock()
    session = db.client.start_session.return_value
    session.in_transaction = True
    return db, session


@unittest.skipUnless(importlib.util.find_spec('pymongo'), 'Install pymongo to exercise MongoDB transaction semantics')
class MongoTransactionRegression(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'VANI_STORAGE': 'mongodb'})
        self.env.start()
        self.db, self.session = fake_database()
        self.database = patch('storage.database', return_value=self.db)
        self.database.start()
        self.backoff = patch('storage._backoff', return_value=True)
        self.backoff.start()

    def tearDown(self):
        self.backoff.stop()
        self.database.stop()
        self.env.stop()

    def test_doctor_intake_only_updates_unstarted_or_doctor_drafts(self):
        from pymongo.errors import DuplicateKeyError
        self.db.__getitem__.return_value.find_one_and_update.return_value = {'value': 42}
        self.assertTrue(storage.save_doctor_intake('session', {'step': 'name'}, 100, 10))
        query, update = self.db.booking_calls.update_one.call_args.args
        self.assertEqual(query['$or'], [{'expires': {'$lte': 10}}, {'state.step': 'doctor'}])
        self.assertEqual(update['$set']['state']['step'], 'name')
        self.db.booking_calls.update_one.side_effect = DuplicateKeyError('already advanced')
        self.assertFalse(storage.save_doctor_intake('session', {'step': 'doctor'}, 100, 10))
        self.db.client.start_session.assert_not_called()

    def test_readonly_never_starts_session_or_writes_guard(self):
        self.db.__getitem__.return_value.count_documents.return_value = 3
        with storage.MongoStore(readonly=True) as connection:
            self.assertEqual(connection.select('doctors', ['count(*)']).fetchone(), (3,))
            for mutate in (lambda: connection.insert('hospital', {'detail':'x', 'value':'y'}),
                           lambda: connection.update('hospital', {'value':'z'}, {'detail':'x'}),
                           lambda: connection.delete('hospital', {'detail':'x'}),
                           lambda: connection.upsert('hospital', {'detail':'x'}, {'value':'z'}),
                           lambda: connection.execute('BEGIN IMMEDIATE')):
                with self.assertRaisesRegex(RuntimeError, 'Read-only'):
                    mutate()
        self.db.client.start_session.assert_not_called()
        self.db.__getitem__.return_value.update_one.assert_not_called()

    def test_greeting_never_acquires_guard(self):
        rows = [{'detail':'Hospital', 'value':'Fictional Hospital'},
                {'detail':'Location', 'value':'Example City'}]
        self.db.__getitem__.return_value.find.return_value.sort.return_value = rows
        self.assertIn('Fictional Hospital', care.answer('hello')['reply'])
        self.db.client.start_session.assert_not_called()
        self.db.__getitem__.return_value.update_one.assert_not_called()

    def test_nested_front_call_information_reuses_single_read_connection(self):
        rows = [{'detail':'Hospital', 'value':'Fictional Hospital'},
                {'detail':'Location', 'value':'Example City'}]
        self.db.__getitem__.return_value.find.return_value.sort.return_value = rows
        with patch('storage.database', side_effect=[self.db]) as connect:
            self.assertIn('Fictional Hospital', front_call.answer('test-read', 'who is this')['reply'])
        self.assertEqual(connect.call_count, 1)
        self.db.client.start_session.assert_not_called()
        self.db.__getitem__.return_value.update_one.assert_not_called()

    def test_many_information_questions_have_no_write_contention(self):
        self.db.__getitem__.return_value.find.return_value.sort.return_value = [
            {'detail':'Hospital', 'value':'Fictional Hospital'},
            {'detail':'Location', 'value':'Example City'}]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            replies = list(pool.map(lambda _: care.answer('hello')['reply'], range(32)))
        self.assertTrue(all('Fictional Hospital' in reply for reply in replies))
        self.db.client.start_session.assert_not_called()
        self.db.__getitem__.return_value.update_one.assert_not_called()

    def test_public_greeting_is_readonly_without_binding_sms(self):
        import public_api
        collections = {name: MagicMock() for name in ('booking_calls', 'hospital')}
        collections['booking_calls'].find.return_value.sort.return_value = []
        collections['hospital'].find.return_value.sort.return_value = [
            {'detail':'Hospital', 'value':'Fictional Hospital'},
            {'detail':'Location', 'value':'Example City'}]
        self.db.__getitem__.side_effect = collections.__getitem__
        with patch('public_api.delivery.bind') as bind:
            self.assertIn('Fictional Hospital', public_api.answer('public-test', 'hello')['reply'])
        bind.assert_not_called()
        self.db.client.start_session.assert_not_called()
        for collection in collections.values():
            collection.update_one.assert_not_called()

    def test_public_directory_question_without_sms_is_readonly(self):
        import public_api
        collections = {name: MagicMock() for name in ('booking_calls', 'doctors', 'departments')}
        for collection in collections.values():
            collection.find.return_value.sort.return_value = []
        collections['departments'].find.return_value.sort.return_value = [
            {'name':'Pharmacy', 'hours':'8 AM to 10 PM'}]
        self.db.__getitem__.side_effect = collections.__getitem__
        with patch.dict(os.environ, {'VANI_DEMO_MODE':'false', 'TWILIO_ACCOUNT_SID':'',
                                    'TWILIO_AUTH_TOKEN':'', 'TWILIO_PHONE_NUMBER':''}):
            reply = public_api.answer('public-test', 'Where is the pharmacy?')['reply']
        self.assertIn('Pharmacy', reply)
        self.db.client.start_session.assert_not_called()
        for collection in collections.values():
            collection.update_one.assert_not_called()

    def test_complete_callback_is_replayed_after_transient_body_error(self):
        calls = []
        def operation(connection):
            calls.append(connection)
            if len(calls) == 1:
                raise LabelledError('TransientTransactionError')
            return 'committed'
        self.assertEqual(care.transact(operation), 'committed')
        self.assertEqual(len(calls), 2)
        self.assertIsNot(calls[0], calls[1])
        self.assertEqual(self.session.abort_transaction.call_count, 1)
        self.assertEqual(self.session.commit_transaction.call_count, 1)

    def test_transient_commit_error_replays_whole_callback(self):
        self.session.commit_transaction.side_effect = [LabelledError('TransientTransactionError'), None]
        callback = MagicMock(return_value='reserved')
        self.assertEqual(care.transact(callback), 'reserved')
        self.assertEqual(callback.call_count, 2)
        self.assertEqual(self.session.abort_transaction.call_count, 1)

    def test_unknown_commit_retries_commit_without_replaying_booking(self):
        self.session.commit_transaction.side_effect = [LabelledError('UnknownTransactionCommitResult'), None]
        callback = MagicMock(return_value='booking-reference')
        self.assertEqual(care.transact(callback), 'booking-reference')
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(self.session.commit_transaction.call_count, 2)
        self.session.abort_transaction.assert_not_called()

    def test_unknown_commit_exhaustion_must_not_replay_or_claim_failure(self):
        self.session.commit_transaction.side_effect = LabelledError('UnknownTransactionCommitResult')
        callback = MagicMock(return_value='booking-reference')
        with self.assertRaises(storage.TransactionRetryExhausted) as caught:
            care.transact(callback, max_attempts=3)
        self.assertTrue(caught.exception.outcome_unknown)
        self.assertEqual(caught.exception.stage, 'commit')
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(self.session.commit_transaction.call_count, 3)
        self.session.abort_transaction.assert_not_called()

    def test_transient_retry_attempts_are_bounded(self):
        callback = MagicMock(side_effect=LabelledError('TransientTransactionError'))
        with self.assertRaises(storage.TransactionRetryExhausted) as caught:
            care.transact(callback, max_attempts=3)
        self.assertFalse(caught.exception.outcome_unknown)
        self.assertEqual(callback.call_count, 3)

    def test_guard_contention_is_bounded_and_retried_before_callback(self):
        self.db.__getitem__.return_value.update_one.side_effect = [
            LabelledError('TransientTransactionError'), MagicMock(matched_count=1)]
        callback = MagicMock(return_value='ok')
        self.assertEqual(care.transact(callback), 'ok')
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(self.db.client.start_session.call_count, 2)

    def test_nontransient_errors_are_not_replayed(self):
        callback = MagicMock(side_effect=ValueError('invalid booking'))
        with self.assertRaisesRegex(ValueError, 'invalid booking'):
            care.transact(callback)
        self.assertEqual(callback.call_count, 1)

    def test_resource_guards_are_stable_and_do_not_acquire_global_guard(self):
        with storage.MongoStore(guards=['bed:B09', 'bed:B04', 'bed:B09']):
            pass
        keys = [call.args[0]['_id'] for call in self.db.__getitem__.return_value.update_one.call_args_list
                if '$inc' in call.args[1]]
        self.assertEqual(keys, ['guard:bed:B04', 'guard:bed:B09'])

    def test_plain_context_cannot_replay_callers_statements(self):
        callbacks = 0
        with self.assertRaises(LabelledError):
            with storage.MongoStore():
                callbacks += 1
                raise LabelledError('TransientTransactionError')
        self.assertEqual(callbacks, 1)


class SQLiteTransactionRegression(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'isolated.sqlite'
        self.env = patch.dict(os.environ, {'VANI_STORAGE':'sqlite'})
        self.env.start()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript('CREATE TABLE appointments(id TEXT PRIMARY KEY, doctor TEXT, date TEXT, time TEXT, status TEXT);'
                "CREATE UNIQUE INDEX slot ON appointments(doctor,date,time) WHERE status='Confirmed';")

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_readonly_connection_rejects_writes(self):
        with storage.connect(self.path, readonly=True) as connection:
            self.assertEqual(connection.select('appointments', ['count(*)']).fetchone(), (0,))
            with self.assertRaises(sqlite3.OperationalError):
                connection.insert('appointments', {'id':'A01'})

    def test_failure_rolls_back_complete_callback(self):
        def operation(connection):
            connection.insert('appointments', {'id':'A01'})
            raise ValueError('rollback')
        with self.assertRaises(ValueError):
            storage.run_transaction(self.path, operation)
        with storage.connect(self.path, readonly=True) as connection:
            self.assertEqual(connection.select('appointments', ['count(*)']).fetchone(), (0,))

    def test_simultaneous_booking_checks_cannot_double_book_and_survive_reopen(self):
        def reserve(reference):
            def operation(connection):
                where = {'doctor':'D01', 'date':'2030-01-01', 'time':'10:00', 'status':'Confirmed'}
                if connection.select('appointments', ['id'], where).fetchone():
                    return False
                connection.insert('appointments', {'id':reference, **where})
                return True
            return storage.run_transaction(self.path, operation)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, ['A01', 'A02']))
        self.assertEqual(sorted(results), [False, True])
        with storage.connect(self.path, readonly=True) as fresh:
            self.assertEqual(fresh.select('appointments', ['count(*)']).fetchone(), (1,))


if __name__ == '__main__':
    unittest.main(verbosity=2)
