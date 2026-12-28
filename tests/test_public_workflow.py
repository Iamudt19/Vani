"""Real HTTP public workflow, isolated SQLite, no outbound provider requests."""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

ROOT=Path(__file__).resolve().parents[1]


class PublicWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.database=Path(cls.tmp.name)/'public.sqlite'
        env=dict(os.environ,PORT='0',VANI_STORAGE='sqlite',VANI_DB=str(cls.database),
                 VANI_PUBLIC_WORKFLOW='booking',VANI_DEMO_MODE='true',VANI_TTS_MODE='browser',
                 VANI_SESSION_SECRET='isolated-test-secret-never-deploy-123456789',
                 VANI_ADMIN_TOKEN='isolated-admin-secret-never-deploy-123456789',
                 RAZORPAY_KEY_ID='',RAZORPAY_KEY_SECRET='',RAZORPAY_WEBHOOK_SECRET='',
                 GMAIL_ADDRESS='',GMAIL_APP_PASSWORD='',TWILIO_ACCOUNT_SID='',TWILIO_AUTH_TOKEN='')
        script="""
import http.server,runpy,sys
sys.path.insert(0,'server/voice')
original=http.server.ThreadingHTTPServer.server_activate
def activate(server):
    original(server)
    print('BOUND',server.server_address[1],flush=True)
http.server.ThreadingHTTPServer.server_activate=activate
runpy.run_path('server/voice/careplus_app.py',run_name='__main__')
"""
        cls.proc=subprocess.Popen([sys.executable,'-X','utf8','-c',script],cwd=ROOT,env=env,
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        for line in cls.proc.stdout:
            if line.startswith('BOUND '):
                cls.port=int(line.split()[1]);break
        else:
            raise RuntimeError('Public test server failed: '+cls.proc.stderr.read()[-1000:])

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate();cls.proc.communicate(timeout=5);cls.tmp.cleanup()

    def request(self,path,data=None,method='POST',headers=None):
        with closing(http.client.HTTPConnection('127.0.0.1',self.port,timeout=8)) as client:
            client.request(method,path,json.dumps(data or {}),{'Content-Type':'application/json',**(headers or {})})
            response=client.getresponse()
            raw=response.read()
            try:payload=json.loads(raw)
            except ValueError:payload={}
            return response.status,payload

    def test_v8_directory_on_public_call(self):
        sid=self.session()
        fee=self.ask(sid,'What is the consultation fee for Dr. Sharma?')
        self.assertEqual(fee.get('replyModel'),'vani-v8-cached')
        self.assertIn('800',fee['reply'])
        slot=self.ask(sid,'When is Dr. Sharma available?')
        self.assertIn('IST',slot['reply'])
        self.assertNotIn('booking',slot)

    def session(self):
        status,data=self.request('/api/session')
        self.assertEqual(status,200)
        return data['session']

    def ask(self,sid,text):
        status,data=self.request('/api/ask',dict(session=sid,question=text))
        self.assertEqual(status,200,data)
        return data

    def test_session_tampering_and_missing_session(self):
        self.assertEqual(self.request('/api/ask',{'question':'hello'})[0],401)
        sid=self.session()
        self.assertEqual(self.request('/api/ask',{'session':sid[:-1]+'X','question':'hello'})[0],401)

    def test_public_qr_is_visible_without_staff_token(self):
        with closing(http.client.HTTPConnection('127.0.0.1',self.port,timeout=8)) as client:
            client.request('GET','/api/qr')
            response=client.getresponse()
            self.assertEqual(response.status,200)
            self.assertIn('image/svg+xml',response.getheader('Content-Type'))
            self.assertIn(b'<svg',response.read())

    def test_direct_booking_catalogue_and_form_start(self):
        status, options=self.request('/api/public-booking/options',method='GET')
        self.assertEqual(status,200)
        self.assertTrue(options['doctors'])
        self.assertTrue(options['labTests'])
        self.assertNotIn('email',options)
        self.assertEqual(self.request('/api/public-booking/start',
            {'service':'Doctor','email':'bad','consent':True})[0],400)
        self.assertEqual(self.request('/api/public-booking/start',
            {'service':'Doctor','email':'test@example.com','consent':False})[0],400)
        status, form=self.request('/api/public-booking/start',
            {'service':'Doctor','email':'test@example.com','consent':True})
        self.assertEqual(status,200)
        status, detail=self.request('/api/booking-form?token='+form['token'],method='GET')
        self.assertEqual(status,200)
        self.assertEqual(detail['service'],'Doctor')
        status, error=self.request('/api/booking-form/submit',{'token':form['token'],'consent':True})
        self.assertEqual(status,400)
        self.assertIn('name',error['error'])

    def test_direct_bed_form_submits_and_retries_idempotently(self):
        from datetime import datetime, timedelta, timezone
        ist=timezone(timedelta(hours=5,minutes=30))
        arrival=(datetime.now(ist)+timedelta(days=4)).strftime('%Y-%m-%dT%H:%M')
        status, form=self.request('/api/public-booking/start',
            {'service':'Bed','email':'test@example.com','consent':True})
        self.assertEqual(status,200)
        payload=dict(token=form['token'],name='Test Patient',mobile='9876543210',age=30,
                     kind='General',days=1,arrival=arrival,consent=True)
        status, first=self.request('/api/booking-form/submit',payload)
        self.assertEqual(status,200,first)
        status, second=self.request('/api/booking-form/submit',payload)
        self.assertEqual(status,200,second)
        self.assertEqual(first['reference'],second['reference'])
        self.assertTrue(second['already'])

    def test_reminder_capability_survives_session_renewal(self):
        mailbox=str(uuid.uuid4())
        first=self.request('/api/session',{'mailbox':mailbox})[1]['session']
        second=self.request('/api/session',{'mailbox':mailbox})[1]['session']
        self.assertEqual(first.split('.')[0],uuid.UUID(mailbox).hex)
        self.assertEqual(first.split('.')[0],second.split('.')[0])
        status,data=self.request('/api/reminders',{'session':first,'mailbox':str(uuid.uuid4())})
        self.assertEqual(status,200);self.assertEqual(data['items'],[])
        self.assertEqual(self.request('/api/session',{'mailbox':'not-a-capability'})[0],400)

    def test_health_and_readiness_do_not_load_models(self):
        self.assertEqual(self.request('/health',method='GET')[1],{'alive':True,'storage':'SQLite'})
        status,data=self.request('/ready',method='GET')
        self.assertEqual(status,200);self.assertTrue(data['ready']);self.assertEqual(data['tts'],'browser')

    def test_unauthorized_staff_and_patient_data(self):
        for path in ('/api/records','/api/storage','/api/desk'):
            self.assertEqual(self.request(path,method='GET')[0],403)
        for path in ('/api/manual','/api/staff','/api/transfer'):
            self.assertEqual(self.request(path,{'session':self.session()})[0],403)
        self.assertEqual(self.request('/api/storage',method='GET',headers={
            'Authorization':'Bearer isolated-admin-secret-never-deploy-123456789'})[0],200)
        sid=self.session()
        self.assertIn('reception',self.ask(sid,'Show all patient records')['reply'])
        self.assertIn('reception',self.ask(sid,'How many appointments tomorrow?')['reply'])
        reply=self.ask(sid,'appointments')['reply']
        self.assertIn('reception',reply)
        self.assertNotIn('A01',reply)

    def test_origin_and_body_validation(self):
        self.assertEqual(self.request('/api/session',headers={'Origin':'https://example.invalid'})[0],403)
        self.assertEqual(self.request('/api/ask',{'session':self.session(),'question':'x'*401})[0],400)

    def test_authorized_staff_post_does_not_require_patient_session(self):
        headers={'Authorization':'Bearer isolated-admin-secret-never-deploy-123456789'}
        status,records=self.request('/api/records',method='GET',headers=headers)
        self.assertEqual(status,200)
        doctor=dict(zip(records['doctors'][0],records['doctors'][1]))
        status,data=self.request('/api/manual',{
            'action':'fee','doctor':doctor['id'],'fee':doctor['fee']},headers=headers)
        self.assertEqual(status,200,data)
        self.assertEqual(data['message'],'Consultation fee updated.')

    def test_emergency_guidance_does_not_depend_on_optional_providers(self):
        result=self.ask(self.session(),'I have chest pain and cannot breathe')
        self.assertTrue(result['safety'])
        self.assertIn('emergency services',result['reply'])

    def test_cancel_it_releases_current_request_through_http(self):
        import sqlite3
        sid=self.session()
        for question in ('Book a general bed', 'tomorrow at 10 AM', 'two days'):
            result=self.ask(sid,question)
        self.assertTrue(result.get('step'),result)
        result=self.ask(sid,'Please cancel this request')
        self.assertTrue(result.get('cancelled'),result)
        self.assertEqual(result.get('step'),'')
        self.assertLessEqual(len(result['reply'].split()),12)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM booking_calls WHERE session=?',(sid,)).fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM bookings WHERE session=? AND status='On Hold'",(sid,)).fetchone()[0],0)

    def test_three_language_switches_are_accepted_by_http(self):
        sid=self.session()
        for question,lang,word in (
            ('Please reply in Kannada','kn','ಕನ್ನಡ'),
            ('ನಮಸ್ಕಾರ','kn','ನೀವು'),
            ('Please reply in Hindi','hi','हिंदी'),
            ('Please reply in English','en','English'),
        ):
            result=self.ask(sid,question)
            self.assertEqual(result['detectedLang'],lang,result)
            self.assertIn(word,result['reply'])

    def test_hindi_and_kannada_transcript_texts_receive_replies(self):
        sid=self.session()
        for question,lang,word in (
            ('I am रवि','hi','रवि'),
            ('नमस्ते','hi','आप'),
            ('ನಮಸ್ಕಾರ','kn','ನೀವು'),
        ):
            status,result=self.request('/api/ask',{'session':sid,'question':question,'lang':lang})
            self.assertEqual(status,200,result)
            self.assertEqual(result['detectedLang'],lang,result)
            self.assertIn(word,result['reply'])

    def test_hindi_stomach_pain_gets_a_care_offer_without_creating_a_booking(self):
        result=self.ask(self.session(),'मेरा पेट दर्द कर रहा है')
        self.assertEqual(result.get('topic'), 'doctors')
        self.assertEqual(result['detectedLang'],'hi')
        self.assertIn('डॉक्टर',result['reply'])
        self.assertIn('मदद',result['reply'])
        self.assertNotIn('booking',result)
        self.assertNotIn('handoff',result)

    def test_transcription_requires_a_signed_session(self):
        status,_=self.request('/api/transcribe',{'session':'invalid','audio':'YQ==','mime':'audio/webm'})
        self.assertEqual(status,401)

    def test_transcription_validates_audio_before_using_provider(self):
        status,data=self.request('/api/transcribe',{'session':self.session(),'audio':'invalid!','mime':'audio/webm'})
        self.assertEqual(status,400,data)
        self.assertIn('recording',data['error'])

    def test_greeting_and_information_do_not_write(self):
        import sqlite3
        sid=self.session()
        def totals():
            with closing(sqlite3.connect(self.database)) as db:
                return tuple(db.execute('SELECT count(*) FROM '+table).fetchone()[0]
                             for table in ('booking_calls','desk_calls','desk_events','sms_calls'))
        before=totals()
        self.assertIn('Hospital',self.ask(sid,'hello')['reply'])
        self.assertIn('400',self.ask(sid,'How much is ECG?')['reply'])
        self.assertEqual(before,totals())

    def test_persisted_booking_and_payment_ownership(self):
        import sqlite3
        sid=self.session()
        for q in ('Book appointment with Sharma','yes','Example Patient','9876543210'):
            data=self.ask(sid,q)
        self.ask(sid,data['otp'])
        result=self.ask(sid,'confirm')
        ref=result['booking']
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT status FROM appointments WHERE id=?',(ref,)).fetchone()[0],'Confirmed')
        self.assertEqual(self.request('/api/payment-status',{'session':self.session(),'reference':ref})[0],400)
        status,payment=self.request('/api/payment-status',{'session':sid,'reference':ref})
        self.assertEqual(status,200);self.assertFalse(payment['paid'])
        status,counter=self.request('/api/payment',{'session':sid,'reference':ref,'action':'counter'})
        self.assertEqual(status,200);self.assertFalse(counter['paid'])
        self.assertEqual(counter['booking_state'],'pay_at_counter')
        self.assertEqual(self.request('/api/payment',{'session':sid,'reference':ref,'action':'sandbox'})[0],403)
        self.assertIn(self.request('/api/create-order',{'session':sid,'reference':ref})[0],(401,503))

    def test_voice_fallback_and_payment_methods(self):
        sid=self.session()
        data=dict(session=sid,text='Hello',voice='af_heart',speed=.9)
        status,result=self.request('/api/voice',data)
        self.assertEqual(status,409);self.assertEqual(result['code'],'browser_tts')
        for path in ('/api/create-order','/api/payment-status'):
            self.assertEqual(self.request(path,method='GET')[0],403)
        self.assertEqual(self.request('/api/razorpay/webhook',{'event':'payment.captured'})[0],503)

    def test_vercel_has_only_intended_public_rewrites(self):
        config=json.loads((ROOT/'web/call/vercel.json').read_text())
        sources={row['source'] for row in config['rewrites']}
        for route in ('/api/session','/api/create-order','/api/verify-payment','/api/payment-status','/api/payment'):
            self.assertIn(route,sources)
        self.assertNotIn('/api/records',sources)


if __name__=='__main__':unittest.main()
