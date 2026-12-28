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
