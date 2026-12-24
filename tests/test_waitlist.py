"""Waitlist lifecycle and booking contention, using isolated application stores."""
import concurrent.futures
import datetime as dt
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'server/voice'))
import booking
import care
import services
import waitlist


class WaitlistFlows:
    def add(self, name='Waiting Patient', mobile='9876543210', service='Doctor', resource='D01', **extra):
        return waitlist.action(dict(action='Add', service=service, resource=resource, patient=name,
            mobile=mobile, earliest='2026-12-21T09:00', latest='2026-12-21T13:00', consent=True, **extra))

    def book(self, service='Doctor', resource='D01', hour=10, name='Original Patient'):
        with care.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            start=int(self.current.replace(hour=hour).timestamp())
            draft=dict(service=service, resource=resource, start=start, name=name, mobile='9987654321', action='book')
            self.assertTrue(services.available(c,draft,start))
            return services.apply(c,draft)

    def snapshot(self):
        with care.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            return waitlist.snapshot(c)

    def offers(self):
        return [a for a in self.snapshot()['alerts'] if a['status']=='Offered']

    def test_staff_cancel_creates_one_persistent_offer_and_masks_mobile(self):
        original=self.book()
        first=self.add()['id']
        second=self.add('Second Patient','9765432109')['id']
        self.assertIn('cancelled',booking.staff('Cancel',original))
        offer=self.offers()[0]
        self.assertEqual(offer['entry'],first)
        self.assertEqual(offer['source'],original)
        self.assertIn('Waiting Patient',offer['message'])
        self.assertIn('not a confirmed booking',offer['message'])
        self.assertEqual(offer['expires'],int(self.current.timestamp())+600)
        for _ in range(2):
            data=self.snapshot()
            self.assertEqual(len(data['alerts']),1)
            self.assertEqual([e['status'] for e in data['entries']],['Offered','Waiting'])
            self.assertNotIn('mobile',data['entries'][0])
            self.assertEqual(data['entries'][0]['mobileSuffix'],'3210')
        self.assertNotEqual(first,second)

    def test_accept_books_with_contact_and_blocks_duplicate_accept(self):
        original=self.book()
        entry=self.add()['id']
        booking.staff('Cancel',original)
        alert=self.offers()[0]
        def accept(_):
            return waitlist.action(dict(action='Accept',id=alert['id']))
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results=list(pool.map(accept,range(2)))
        self.assertEqual(sum(r['ok'] for r in results),1)
        reference=next(r['booking'] for r in results if r['ok'])
        with care.connect() as c:
            new=services.existing(c,reference)
            self.assertEqual(new['original'],alert['start'])
            self.assertEqual(new['mobile'],'9876543210')
            self.assertEqual(c.select('appointments',['patient'],{'id':reference}).fetchone()[0],'Waiting Patient')
        data=self.snapshot()
        self.assertEqual(data['entries'][0]['id'],entry)
        self.assertEqual(data['entries'][0]['status'],'Booked')
        self.assertEqual(data['entries'][0]['booking'],reference)
        self.assertEqual(data['alerts'][0]['status'],'Accepted')

    def test_offer_blocks_staff_and_call_booking(self):
        original=self.book()
        other=self.book(hour=11)
        self.add()
        booking.staff('Cancel',original)
        self.assertIn('Unavailable',booking.staff('Reschedule',other,'2026-12-21T10:00'))
        with care.connect() as c:
            self.assertEqual(services.existing(c,other)['original'],int(self.current.replace(hour=11).timestamp()))
        result=booking.turn('another-caller','Book appointment with Sharma','')
        self.assertEqual(result['step'],'time')
        result=booking.turn('another-caller','2026-12-21 at 10 am','')
        self.assertEqual(result['step'],'time')
        self.assertIn('Unavailable',result['reply'])

    def test_decline_passes_to_next_and_keeps_patient_waiting(self):
        original=self.book()
        first=self.add()['id']
        second=self.add('Second Patient','9765432109')['id']
        booking.staff('Cancel',original)
        alert=self.offers()[0]
        self.assertTrue(waitlist.action(dict(action='Decline',id=alert['id']))['ok'])
        self.assertEqual(self.offers()[0]['entry'],second)
        self.assertEqual(next(e for e in self.snapshot()['entries'] if e['id']==first)['status'],'Waiting')
        self.assertFalse(waitlist.action(dict(action='Decline',id=alert['id']))['ok'])

    def test_expired_offer_passes_to_next_and_cannot_be_accepted(self):
        original=self.book()
        self.add()
        second=self.add('Second Patient','9765432109')['id']
        booking.staff('Cancel',original)
        alert=self.offers()[0]
        self.current+=dt.timedelta(seconds=600)
        result=waitlist.action(dict(action='Accept',id=alert['id']))
        self.assertFalse(result['ok'])
        self.assertEqual(self.offers()[0]['entry'],second)

    def test_withdraw_releases_offer_and_removes_patient(self):
        original=self.book()
        first=self.add()['id']
        second=self.add('Second Patient','9765432109')['id']
        booking.staff('Cancel',original)
        result=waitlist.action(dict(action='Withdraw',id=first))
        self.assertTrue(result['ok'])
        self.assertEqual(self.offers()[0]['entry'],second)
        self.assertEqual(self.snapshot()['entries'][0]['status'],'Withdrawn')

    def test_reschedule_releases_original_only_after_success(self):
        original=self.book()
        self.add()
        self.assertIn('Unavailable',booking.staff('Reschedule',original,'2026-12-21T23:00'))
        self.assertFalse(self.offers())
        self.assertIn('moved',booking.staff('Reschedule',original,'2026-12-21T11:00'))
        self.assertEqual(self.offers()[0]['start'],int(self.current.replace(hour=10).timestamp()))

    def test_verified_caller_cancel_creates_offer(self):
        original=self.book()
        self.add()
        self.assertEqual(booking.turn('caller','Cancel booking '+original,'')['step'],'mobile')
        code=booking.turn('caller','9987654321','')['otp']
        self.assertEqual(booking.turn('caller',code,'')['step'],'confirm')
        self.assertEqual(booking.turn('caller','confirm','')['booking'],original)
        self.assertEqual(len(self.offers()),1)

    def test_shared_lab_calendar_matches_different_test_and_holds_department(self):
        original=self.book(service='Lab',resource='CBC')
        self.add(service='Lab',resource='Thyroid')
        booking.staff('Cancel',original)
        alert=self.offers()[0]
        self.assertIn('Thyroid',alert['message'])
        with care.connect() as c:
            self.assertFalse(services.available(c,dict(service='Lab',resource='Blood sugar'),alert['start']))
        result=waitlist.action(dict(action='Accept',id=alert['id']))
        self.assertTrue(result['ok'])
        with care.connect() as c:
            self.assertEqual(c.select('labs',['test','fee'],{'id':result['booking']}).fetchone(),('Thyroid',600))

    def test_matching_excludes_wrong_doctor_and_window(self):
        original=self.book()
        self.add(resource='D03')
        later=dict(action='Add',service='Doctor',resource='D01',patient='Later Patient',mobile='9765432109',
            earliest='2026-12-21T10:15',latest='2026-12-21T13:00',consent=True)
        waitlist.action(later)
        eligible=self.add('Eligible Patient','9654321098')['id']
        booking.staff('Cancel',original)
        self.assertEqual(self.offers()[0]['entry'],eligible)

    def test_cancel_before_enrolment_and_do_not_offer_rebooked_slot(self):
        original=self.book()
        booking.staff('Cancel',original)
        rebooked=self.book()
        self.add()
        self.assertFalse(self.offers())
        booking.staff('Cancel',rebooked)
        self.assertEqual(len(self.offers()),1)

    def test_expiry_never_offers_a_started_appointment(self):
        original=self.book()
        self.add()
        booking.staff('Cancel',original)
        self.current=self.current.replace(hour=10)
        self.assertFalse(self.offers())
        self.assertEqual(self.snapshot()['alerts'][0]['status'],'Expired')

    def test_duplicate_enrolment_and_invalid_input(self):
        first=self.add()['id']
        duplicate=self.add(mobile='+919876543210')
        self.assertFalse(duplicate['ok'])
        self.assertEqual(duplicate['id'],first)
        base=dict(action='Add',service='Doctor',resource='D01',patient='Valid Patient',mobile='9765432109',
            earliest='2026-12-21T09:00',latest='2026-12-21T13:00',consent=True)
        for invalid in (dict(service='Bed'),dict(resource='missing'),dict(patient=' '),dict(mobile='123'),
                        dict(earliest='bad'),dict(latest='2026-12-21T09:15'),dict(consent=False),dict(earliest=None)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                waitlist.action(dict(base,**invalid))
        self.assertEqual(len(self.snapshot()['entries']),1)

    def test_expired_window_and_short_window_do_not_receive_offer(self):
        self.add()
        self.current=self.current.replace(hour=13)
        self.assertEqual(self.snapshot()['entries'][0]['status'],'Expired')
        self.assertFalse(self.offers())

    def test_cancel_transaction_rolls_back_offer_with_booking(self):
        original=self.book()
        self.add()
        with self.assertRaises(RuntimeError):
            with care.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                old=services.existing(c,original)
                services.apply(c,dict(old,key=original,action='cancel'))
                self.assertEqual(len(waitlist.rows(c,'waitlist_alerts')),1)
                raise RuntimeError('abort')
        self.assertFalse(self.offers())
        with care.connect() as c:
            self.assertIsNotNone(services.existing(c,original))

    def test_external_booking_invalidates_offer_before_acceptance(self):
        original=self.book()
        self.add()
        booking.staff('Cancel',original)
        offer=self.offers()[0]
        # Simulate an external database edit bypassing normal booking checks.
        with care.connect() as c:
            c.update('appointments',{'status':'Confirmed'},{'id':original})
        self.assertFalse(waitlist.action(dict(action='Accept',id=offer['id']))['ok'])
        self.assertEqual(self.snapshot()['alerts'][0]['status'],'Unavailable')
        self.assertEqual(self.snapshot()['entries'][0]['status'],'Waiting')

    def test_offer_ends_at_appointment_start_when_less_than_ten_minutes_remain(self):
        original=self.book()
        self.add()
        self.current=self.current.replace(hour=9,minute=55)
        booking.staff('Cancel',original)
        offer=self.offers()[0]
        self.assertEqual(offer['expires'],offer['start'])

    def test_action_ids_cannot_be_query_operators(self):
        original=self.book()
        self.add()
        booking.staff('Cancel',original)
        for operation in ('Accept','Decline','Withdraw'):
            for invalid in (None,[],{'$ne':''},123):
                with self.subTest(operation=operation,invalid=invalid),self.assertRaises(ValueError):
                    waitlist.action(dict(action=operation,id=invalid))
        self.assertEqual(len(self.offers()),1)


class SQLiteWaitlist(WaitlistFlows,unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{'VANI_STORAGE':'sqlite'})
        self.env.start()
        self.old_db=care.db
        self.tmp=tempfile.TemporaryDirectory()
        care.db=Path(self.tmp.name)/'waitlist.sqlite'
        self.current=dt.datetime(2026,12,21,8,tzinfo=ZoneInfo('Asia/Kolkata'))
        self.clock=patch('care.now',side_effect=lambda:self.current)
        self.clock.start()
        care.setup();booking.setup();booking.setup()

    def tearDown(self):
        self.clock.stop()
        care.db=self.old_db
        self.tmp.cleanup()
        self.env.stop()


if __name__=='__main__':
    unittest.main(verbosity=2)
