"""Exercise the real waitlist and Reception HTTP handlers without speech or SMS."""
import datetime as dt
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'server/voice'))
import care


class WaitlistHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_db=care.db
        cls.temp=tempfile.TemporaryDirectory()
        cls.environment=patch.dict(os.environ, VANI_STORAGE='sqlite', VANI_DB=cls.temp.name+'/http.sqlite')
        cls.environment.start()
        cls.clock=patch('care.now',return_value=dt.datetime(2026,12,21,8,tzinfo=ZoneInfo('Asia/Kolkata')))
        cls.clock.start()
        # Text API startup no longer imports optional voice models.
        cls.app=importlib.import_module('careplus_app')
        care.db=Path(os.environ['VANI_DB'])
        care.setup();cls.app.booking.setup();cls.app.desk.setup()
        cls.http=cls.app.ThreadingHTTPServer(('127.0.0.1',0),cls.app.Handler)
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True)
        cls.thread.start()
        cls.base=f'http://127.0.0.1:{cls.http.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown();cls.http.server_close();cls.thread.join()
        cls.clock.stop();cls.environment.stop()
        care.db=cls.old_db
        cls.temp.cleanup()

    def request(self,path,data=None):
        req=Request(self.base+path, data=json.dumps(data).encode() if data is not None else None,
                    headers={'Content-Type':'application/json'})
        try:
            response=urlopen(req,timeout=10)
        except HTTPError as exc:
            response=exc
        with response:
            return response.status,json.load(response)

    def test_invalid_input_is_json_with_actionable_error(self):
        status,result=self.request('/api/waitlist',dict(action='Add',service='Doctor',resource='D01'))
        self.assertEqual(status,400)
        self.assertFalse(result['ok'])
        self.assertIn('patient name',result['message'])

    def test_reception_cancel_offer_accept_and_schedule(self):
        with patch.object(self.app.delivery,'send') as sms:
            status,booked=self.request('/api/manual',dict(action='appointment',doctor='D01',name='Original Patient',
                mobile='9987654321',time='2026-12-21T10:00'))
            self.assertEqual(status,200)
            reference=booked['message'].split()[0]
            status,added=self.request('/api/waitlist',dict(action='Add',service='Doctor',resource='D01',patient='HTTP Patient',
                mobile='9876543210',earliest='2026-12-21T09:00',latest='2026-12-21T13:00',consent=True))
            self.assertEqual(status,200)
            self.assertTrue(added['ok'])
            _,cancelled=self.request('/api/staff',dict(action='Cancel',id=reference))
            self.assertIn('cancelled',cancelled['message'])
            _,desk=self.request('/api/desk')
            self.assertEqual(desk['storage'],'SQLite')
            offer=next(a for a in desk['waitlist']['alerts'] if a['status']=='Offered')
            self.assertEqual(offer['entry'],added['id'])
            self.assertNotIn('9876543210',json.dumps(desk['waitlist']))
            _,result=self.request('/api/waitlist',dict(action='Accept',id=offer['id']))
            self.assertTrue(result['ok'])
            _,desk=self.request('/api/desk')
            scheduled=next(s for s in desk['schedule'] if s['id']==result['booking'])
            self.assertEqual(scheduled['patient'],'HTTP Patient')
            self.assertEqual(scheduled['status'],'Confirmed')
            self.assertEqual(desk['waitlist']['entries'][0]['status'],'Booked')
            _,stale=self.request('/api/waitlist',dict(action='Accept',id=offer['id']))
            self.assertFalse(stale['ok'])
            sms.assert_not_called()


if __name__=='__main__':
    unittest.main(verbosity=2)
