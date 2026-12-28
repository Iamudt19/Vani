import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server/voice'))
import booking
import care
import desk
import public_dashboard
import public_api


class PublicDashboardTest(unittest.TestCase):
    def test_private_routes_never_open_without_staff_token(self):
        with patch.dict(os.environ, {'VANI_ADMIN_TOKEN':'', 'VANI_REQUIRE_ADMIN_AUTH':'false'}):
            self.assertFalse(public_api.admin({}))
        with patch.dict(os.environ, {'VANI_ADMIN_TOKEN':'x'*32}):
            self.assertFalse(public_api.admin({}))
            self.assertTrue(public_api.admin({'Authorization':'Bearer '+'x'*32}))

    def test_snapshot_excludes_patient_and_session_data(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'VANI_STORAGE':'sqlite'}), \
                patch.object(care, 'db', Path(tmp) / 'test.sqlite'):
            care.setup(); booking.setup(); desk.setup()
            now = booking.stamp()
            with care.connect() as c:
                c.insert('desk_calls', dict(token='PRIVATE-SESSION', started=now, seen=now, ended=None))
                c.insert('desk_events', dict(id=None, token='PRIVATE-SESSION', at=now, language='en',
                         service='Doctor', stage='name', source='CarePlus', reference='PRIVATE-REF', latency=123))
            result = public_dashboard.snapshot()
            self.assertEqual(result['live'], 1)
            self.assertEqual(result['medianMs'], 123)
            self.assertEqual(sum(result['hourly']), 1)
            self.assertEqual(result['activity'][0]['category'], 'Doctor appointments')
            self.assertEqual(result['reasons'][0]['count'], 1)
            self.assertTrue(result['doctors'])
            serialized = json.dumps(result)
            for private in ('PRIVATE-SESSION', 'PRIVATE-REF', 'patient', 'mobile', 'token'):
                self.assertNotIn(private, serialized)
            with care.connect() as c:
                desk.queue_safety_review(c,'PRIVATE-SESSION',now)
                desk.queue_safety_review(c,'PRIVATE-SESSION',now)
            history=public_dashboard.history(0)
            self.assertNotIn('PRIVATE-',json.dumps(history))
            self.assertEqual(len(history['calls'][0]['handoffs']),1)
            self.assertEqual(history['calls'][0]['events'][0]['action'],'Patient details')
            self.assertEqual(public_dashboard.history(1)['calls'],[])
            live = public_dashboard.live_snapshot()
            self.assertEqual(live['live'], 1)
            self.assertEqual(live['activity'][0]['status'], 'Confirming details')
            self.assertEqual(live['activity'][0]['responseMs'], 123)
            self.assertNotIn('PRIVATE-SESSION', json.dumps(live))
            self.assertNotIn('PRIVATE-REF', json.dumps(live))
            self.assertEqual(live['activity'][0]['callRef'], result['activity'][0]['callRef'])

    def test_heartbeat_does_not_reopen_an_ended_call(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'VANI_STORAGE':'sqlite'}), \
                patch.object(care, 'db', Path(tmp) / 'test.sqlite'):
            care.setup(); booking.setup(); desk.setup()
            desk.call('private-session', 'start')
            desk.heartbeat('private-session')
            self.assertEqual(public_dashboard.live_snapshot()['live'], 1)
            desk.call('private-session', 'end')
            desk.heartbeat('private-session')
            self.assertEqual(public_dashboard.live_snapshot()['live'], 0)
