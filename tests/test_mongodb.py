"""Integration checks against a real replica set; never use the application DB."""
import concurrent.futures
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'server/voice'))
sys.path.insert(0,str(ROOT/'scripts'))
import care, booking, services, desk, delivery, checkout, storage, front_call
import reminders
from migrate_mongodb import migrate
from test_waitlist import WaitlistFlows


@unittest.skipUnless(os.getenv('VANI_TEST_MONGODB_URI'), 'Set VANI_TEST_MONGODB_URI to a test replica-set URI')
class MongoIntegration(unittest.TestCase):
    def setUp(self):
        self.name='vani_test_'+uuid.uuid4().hex
        self.env=patch.dict(os.environ,{'VANI_STORAGE':'mongodb','MONGODB_URI':os.environ['VANI_TEST_MONGODB_URI'],'MONGODB_DATABASE':self.name})
        self.env.start()
        self.tmp=tempfile.TemporaryDirectory()
        self.source=Path(self.tmp.name)/'seed.sqlite'
        self.db=storage.database()
        migrate(self.source,self.db)
        self.gmail=patch('payment_email.configured',return_value=False)
        self.gmail.start()
        care.setup();booking.setup();desk.setup()

    def tearDown(self):
        self.gmail.stop()
        self.db.client.drop_database(self.name)
        self.tmp.cleanup()
        self.env.stop()

    def say(self,text,sid='mongo-caller'):
        return desk.record(sid,'en',desk.route(sid,text,'en') or booking.turn(sid,text,''))

    def test_information_and_native_documents(self):
        self.assertIn('5 doctors',self.say('How many doctors?')['reply'])
        self.assertEqual(self.say('How many doctors?')['source'],'MongoDB')
        self.assertIn('900',care.answer("Change Dr. Sharma's consultation fee to 900")['reply'])
        self.assertEqual(self.db.doctors.find_one({'id':'D01'})['fee'],900)
        self.assertIn('added',desk.manual(dict(action='nurse',name='Example Nurse',department='ICU',shift='Night')))
        self.assertIsNotNone(self.db.nurses.find_one({'name':'Example Nurse'}))
        with care.connect() as c:
            self.assertEqual(len(booking.records(c)['beds']),11)
            self.assertEqual(len(desk.console(c)['reviews']),1)

    def test_readonly_greetings_and_nested_information_do_not_write_guard(self):
        before=self.db['_vani_meta'].find_one({'_id':'transaction_guard'})['version']
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            replies=list(pool.map(lambda _:care.answer('hello',readonly=True)['reply'],range(32)))
        self.assertTrue(all('CarePlus Hospital' in reply for reply in replies))
        self.assertIn('CarePlus Hospital',front_call.answer('mongo-information','who is this')['reply'])
        self.assertIn('400',front_call.answer('mongo-information','How much is an ECG?')['reply'])
        after=self.db['_vani_meta'].find_one({'_id':'transaction_guard'})['version']
        self.assertEqual(before,after)

    def test_nested_query_reuses_transaction_and_readers_ignore_writer_guard(self):
        before=self.db['_vani_meta'].find_one({'_id':'transaction_guard'})['version']
        with care.connect() as outer:
            # This previously opened an independent transaction and conflicted
            # with the uncommitted global guard held by outer.
            self.assertIn('CarePlus Hospital',front_call.respond(outer,{},'who is this'))
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                replies=list(pool.map(lambda _:care.answer('hello',readonly=True)['reply'],range(8)))
            self.assertTrue(all('CarePlus Hospital' in reply for reply in replies))
        self.assertEqual(self.db['_vani_meta'].find_one({'_id':'transaction_guard'})['version'],before+1)

    def test_complete_callback_retries_after_real_write_conflict(self):
        retried=threading.Event()
        calls=[]
        original_backoff=storage._backoff
        def backoff(attempt,deadline):
            retried.set()
            return original_backoff(attempt,deadline)
        def operation(connection):
            calls.append(connection)
            fee=connection.select('doctors',['fee'],{'id':'D01'}).fetchone()[0]
            connection.update('doctors',{'fee':fee+1},{'id':'D01'})
            return fee+1
        with patch('storage._backoff',side_effect=backoff):
            with concurrent.futures.ThreadPoolExecutor(1) as pool:
                with care.connect() as owner:
                    owner.update('doctors',{'fee':801},{'id':'D01'})
                    pending=pool.submit(care.transact,operation,guards=[],max_attempts=30,timeout=5)
                    self.assertTrue(retried.wait(2),'Expected a transient conflict against the disposable DB')
                self.assertEqual(pending.result(timeout=6),802)
        self.assertGreaterEqual(len(calls),2)
        self.assertEqual(self.db.doctors.find_one({'id':'D01'})['fee'],802)

    def test_booking_confirmation_payment_and_restart(self):
        for text in ('Book a private bed','now','2 days','Example Patient','32'):
            self.say(text)
        self.assertIsInstance(self.db.booking_calls.find_one({'session':'mongo-caller'})['state'],dict)
        result=self.say('9876543210')
        self.say(result['otp'])
        result=self.say('confirm')
        ref=result['booking']
        self.assertEqual(result['deposit'],500)
        self.assertEqual(self.db.bookings.find_one({'id':ref})['status'],'Reserved')
        self.assertEqual(desk.payment('mongo-caller',dict(action='sandbox',reference=ref))['state'],'Simulated')
        # A fresh repository instance reads the same committed data.
        with storage.MongoStore(self.db) as fresh:
            self.assertEqual(fresh.select('bookings',['patient'],{'id':ref}).fetchone()[0],'Example Patient')
        self.assertIn('Admitted',booking.staff('Admit',ref))
        self.assertIn('Discharged',booking.staff('Discharge','B09'))
        self.assertIn('available',booking.staff('Cleaned','B09'))
        with care.connect() as c:
            self.assertEqual(next(r[4] for r in booking.beds(c) if r[0]=='B09'),'Vacant')

    def test_concurrent_holds(self):
        def hold(sid):
            booking.turn(sid,'Book a private bed','')
            booking.turn(sid,'now','')
            return booking.turn(sid,'2 days','')
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results=list(pool.map(hold,['one','two']))
        self.assertEqual({r['step'] for r in results},{'name','type'})
        self.assertEqual(self.db.bookings.count_documents({'status':'On Hold'}),1)

    def test_staff_summary_and_live_transfer_outcomes(self):
        sid='mongo-transfer'
        for text in ('Book appointment with Sharma','yes','Example Patient','9876543210'):
            draft=self.say(text,sid)
        result=desk.route(sid,'connect me to reception','en',live_transfer=True)
        ref=result['handoff']
        desk.transfer_outcome(sid,ref,'Ringing')
        desk.transfer_outcome(sid,ref,'Connected')
        row=self.db.desk_handoffs.find_one({'id':int(ref[2:])})
        self.assertEqual(row['transfer'],'Connected')
        self.assertEqual(row['status'],'In progress')
        self.assertIn('Example Patient',row['summary'])
        self.assertNotIn('9876543210',row['summary'])
        self.assertNotIn(draft['otp'],row['summary'])

    def test_doctor_lab_and_ambulance(self):
        for index,request in enumerate(('Book appointment with Sharma','Book a CBC','Book an ambulance')):
            sid='service-'+str(index)
            result=self.say(request,sid)
            if index==2:
                for text in ('scheduled','Boring Road','CarePlus Hospital','tomorrow at 10 am'):
                    result=self.say(text,sid)
            else:
                result=self.say('yes',sid)
            self.assertEqual(result['step'],'name')
            self.say('Example Patient',sid)
            result=self.say('9876543210',sid)
            self.say(result['otp'],sid)
            confirmed=self.say('confirm',sid)
            ref=confirmed['booking']
            with care.connect() as c:
                self.assertIsNotNone(services.existing(c,ref))
                self.assertTrue(any(r['id']==ref for r in services.events(c,booking.stamp())))
            self.say('Cancel booking '+ref,sid)
            result=self.say('9876543210',sid)
            self.say(result['otp'],sid)
            self.say('confirm',sid)
            with care.connect() as c:self.assertIsNone(services.existing(c,ref))

    def test_rollback_and_unique_slot(self):
        with self.assertRaises(RuntimeError):
            with care.connect() as c:
                c.update('doctors',{'fee':123},{'id':'D01'})
                raise RuntimeError('abort this operation')
        self.assertEqual(self.db.doctors.find_one({'id':'D01'})['fee'],800)
        from pymongo.errors import DuplicateKeyError
        with self.assertRaises(DuplicateKeyError):
            with care.connect() as c:
                original=c.select('appointments',where={'id':'A01'}).fetchone()
                values=dict(zip(storage.SCHEMA['appointments'],original))
                values['id']='A-duplicate'
                c.insert('appointments',values)
        self.assertIsNone(self.db.appointments.find_one({'id':'A-duplicate'}))

    def test_appointment_reminder_persistence_and_patient_actions(self):
        sid='reminder-patient'
        self.say('Book appointment with Sharma',sid)
        self.say('yes',sid)
        self.say('Fictional Patient',sid)
        result=self.say('9876543210',sid)
        self.say(result['otp'],sid)
        ref=self.say('confirm',sid)['booking']
        inbox_id=str(uuid.uuid4())
        reminders.subscribe(inbox_id,ref)
        self.assertIn('Caller Phone',reminders.send_now(ref))
        item=reminders.inbox(inbox_id)['items'][0]
        reminders.respond(inbox_id,item['id'],'confirm')
        self.assertEqual(self.db.appointment_reminders.find_one({'id':item['id']})['response'],'Confirmed')
        with storage.MongoStore(self.db) as fresh:
            self.assertEqual(reminders.attendance(fresh,ref,item['start']),'Attending')
        reminders.respond(inbox_id,item['id'],'cancel')
        self.assertEqual(self.db.appointments.find_one({'id':ref})['status'],'Cancelled')
        self.assertEqual(reminders.inbox(inbox_id)['items'],[])

    def test_migration_is_idempotent_and_preserves_source(self):
        with care.connect() as c:c.update('doctors',{'fee':975},{'id':'D01'})
        result=migrate(self.source,self.db)
        self.assertTrue(result['already_migrated'])
        self.assertEqual(self.db.doctors.find_one({'id':'D01'})['fee'],975)
        self.assertFalse(self.source.exists())

    def test_migration_copies_existing_records_without_modifying_sqlite(self):
        import hashlib
        import sqlite3
        source=Path(self.tmp.name)/'existing.sqlite'
        old_path=care.db
        try:
            with patch.dict(os.environ,{'VANI_STORAGE':'sqlite'}):
                care.db=source
                care.setup();booking.setup();desk.setup()
                with care.connect() as c:c.update('doctors',{'fee':880},{'id':'D01'})
        finally:care.db=old_path
        before=hashlib.sha256(source.read_bytes()).digest()
        extra_name='vani_test_'+uuid.uuid4().hex
        extra_db=self.db.client[extra_name]
        try:
            result=migrate(source,extra_db)
            self.assertEqual(extra_db.doctors.find_one({'id':'D01'})['fee'],880)
            self.assertEqual(result['counts']['doctors'],5)
            self.assertEqual(hashlib.sha256(source.read_bytes()).digest(),before)
        finally:self.db.client.drop_database(extra_name)


@unittest.skipUnless(os.getenv('VANI_TEST_MONGODB_URI'), 'Set VANI_TEST_MONGODB_URI to a test replica-set URI')
class MongoWaitlist(WaitlistFlows, unittest.TestCase):
    def setUp(self):
        import datetime as dt
        from zoneinfo import ZoneInfo
        self.current=dt.datetime(2026,12,21,8,tzinfo=ZoneInfo('Asia/Kolkata'))
        self.clock=patch('care.now',side_effect=lambda:self.current)
        self.clock.start()
        MongoIntegration.setUp(self)

    def tearDown(self):
        try:
            MongoIntegration.tearDown(self)
        finally:
            self.clock.stop()


if __name__=='__main__':unittest.main(verbosity=2)
