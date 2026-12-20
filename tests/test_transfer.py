"""Staff summary, database migration and private Asterisk handoff checks."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'server/voice'))
import booking,care,desk

spec=importlib.util.spec_from_file_location('transfer_agi',ROOT/'telephony/asterisk/transfer.py')
agi=importlib.util.module_from_spec(spec)
spec.loader.exec_module(agi)


class StaffTransferTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,VANI_STORAGE='sqlite')
        self.env.start()
        self.old_db=care.db
        care.db=Path(self.tmp.name)/'test.sqlite'
        care.setup();booking.setup();desk.setup()

    def tearDown(self):
        care.db=self.old_db
        self.env.stop();self.tmp.cleanup()

    def draft(self,sid):
        for text in ('Book appointment with Sharma','yes','Example Patient','9876543210'):
            result=desk.record(sid,'en',booking.turn(sid,text,''),payments=False)
        return result

    def test_summary_preserves_details_without_code_or_full_mobile(self):
        draft=self.draft('one')
        result=desk.route('one','connect me to reception','en',live_transfer=True)
        summary=result['transfer']['summary']
        for text in ('Example Patient','Sharma','Doctor','3210','Awaiting: otp'):
            self.assertIn(text,summary)
        self.assertNotIn('9876543210',summary)
        self.assertNotIn(draft['otp'],summary)
        with care.connect() as c:
            rows=desk.console(c)['handoffs']
            self.assertEqual(rows[0]['summary'],summary)
            self.assertEqual(rows[0]['transfer'],'Preparing')
        self.assertNotIn('transfer',desk.route('one','transfer me','en',live_transfer=True))

    def test_outcomes_dedupe_retry_and_session_ownership(self):
        result=desk.route('one','transfer me','en',live_transfer=True)
        ref=result['handoff']
        with self.assertRaises(ValueError):desk.transfer_outcome('other',ref,'Connected')
        desk.transfer_outcome('one',ref,'Ringing')
        desk.transfer_outcome('one',ref,'No answer')
        desk.transfer_outcome('one',ref,'No answer')
        retry=desk.route('one','transfer me','en',live_transfer=True)
        self.assertEqual(retry['handoff'],ref)
        self.assertIn('transfer',retry)
        desk.transfer_outcome('one',ref,'Ringing')
        desk.transfer_outcome('one',ref,'Connected')
        desk.transfer_outcome('one',ref,'Cancelled')
        with care.connect() as c:self.assertEqual(desk.console(c)['handoffs'][0]['transfer'],'Connected')

    def test_browser_callback_and_emergency_never_start_live_transfer(self):
        self.assertNotIn('transfer',desk.route('browser','talk to reception','en'))
        self.assertNotIn('transfer',desk.route('callback','call back','en',live_transfer=True))
        self.draft('urgent')
        result=desk.route('urgent','I have chest pain','en',live_transfer=True)
        self.assertTrue(result['safety'])
        self.assertNotIn('transfer',result)
        with care.connect() as c:
            urgent=next(h for h in desk.console(c)['handoffs'] if h['priority']=='Urgent')
            self.assertIn('Example Patient',urgent['summary'])
            self.assertIsNone(c.select('booking_calls',['state'],{'session':'urgent'}).fetchone())

    def test_transfer_request_at_confirm_is_not_mistaken_for_payment(self):
        draft=self.draft('confirm')
        booking.turn('confirm',draft['otp'],'')
        result=desk.route('confirm','connect me to reception','en',live_transfer=True)
        self.assertIn('transfer',result)
        self.assertIn('Awaiting: confirm',result['transfer']['summary'])

    def test_confirmed_booking_summary_and_legacy_migration(self):
        draft=self.draft('booked')
        booking.turn('booked',draft['otp'],'')
        booked=desk.record('booked','en',booking.turn('booked','confirm',''),payments=False)
        result=desk.route('booked','transfer me','en',live_transfer=True)
        self.assertIn('Booking '+booked['booking']+': Confirmed',result['transfer']['summary'])
        with care.connect() as c:
            c.execute('ALTER TABLE desk_handoffs DROP COLUMN summary')
            c.execute('ALTER TABLE desk_handoffs DROP COLUMN transfer')
        desk.setup();desk.setup()
        with care.connect() as c:self.assertEqual(len(desk.console(c)['handoffs']),1)


class AsteriskHelperTests(unittest.TestCase):
    def test_summary_precedes_connection_and_hangup_cleans_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            call_id=str(uuid.uuid4())
            payload=dict(session='sip-test',reference='H-7')
            (directory/(call_id+'.json')).write_text(json.dumps(payload))
            for suffix in ('-summary.wav','-unavailable.wav'):
                (directory/(call_id+suffix)).write_bytes(bytes(46))
            with patch.object(agi,'command') as command,patch.object(agi,'report') as report:
                agi.perform('prepare',call_id,directory=directory)
                self.assertIn('-summary',command.call_args_list[0].args[0])
                self.assertEqual(command.call_args_list[-1].args[0],'SET VARIABLE VANI_TRANSFER "1"')
                agi.perform('accepted',call_id,directory=directory)
                report.assert_called_with(payload,'Connected')
                agi.perform('cleanup',call_id,'ANSWER',directory)
                self.assertEqual(list(directory.iterdir()),[])

    def test_no_answer_and_missing_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp);call_id=str(uuid.uuid4())
            payload=dict(session='sip-test',reference='H-8')
            (directory/(call_id+'.json')).write_text(json.dumps(payload))
            with patch.object(agi,'command') as command,patch.object(agi,'report') as report:
                agi.perform('prepare',call_id,directory=directory)
                command.assert_not_called();report.assert_called_with(payload,'Failed')
                agi.perform('cleanup',call_id,'NOANSWER',directory)
                report.assert_called_with(payload,'No answer')
            with self.assertRaises(ValueError):agi.perform('prepare','../../etc/passwd',directory=directory)

    def test_staff_hangup_during_summary_is_not_reported_as_connected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp);call_id=str(uuid.uuid4())
            payload=dict(session='sip-test',reference='H-9')
            (directory/(call_id+'.json')).write_text(json.dumps(payload))
            with patch.object(agi,'report') as report:
                agi.perform('cleanup',call_id,'ANSWER',directory)
                report.assert_called_with(payload,'Cancelled')


if __name__=='__main__':unittest.main()
