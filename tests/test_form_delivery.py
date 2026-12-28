import os,sys,time,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'server/voice'),str(root)]
import care,booking,desk,booking_forms as forms,checkout,durable_jobs,demo_capacity,public_api

class FormFlow(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(care,'db',Path(tmp.name)/'db'))
        self.enterContext(patch.dict(os.environ,VANI_STORAGE='sqlite',VANI_DEMO_MODE='false',
            RAZORPAY_MODE='test',RAZORPAY_KEY_ID='rzp_test_example',RAZORPAY_KEY_SECRET='example',
            TWILIO_ACCOUNT_SID='fixture',TWILIO_AUTH_TOKEN='fixture',TWILIO_PHONE_NUMBER='fixture'))
        self.enterContext(patch('payment_email.configured',return_value=True))
        self.mail=self.enterContext(patch('payment_email.transmit'))
        self.api=self.enterContext(patch.object(checkout,'client')).return_value.payment_link
        care.setup();booking.setup();desk.setup()
        self.sid=public_api.new_session()['session']
        self.addCleanup(forms.clear,self.sid)

    def test_timeout_recovers_original_link(self):
        import public_checkout
        forms.create_and_email('demo@example.org','Doctor',{})
        with care.connect(readonly=True) as c:
            req,token=c.select('booking_forms',['id','token']).fetchone()
        slot=forms.load_form(token)['doctors'][0]['slots'][2]
        ref=forms.submit_form(token,dict(name='Example Patient',mobile='9876543210',consent=True,doctor='D01',arrival=slot))['reference']
        self.api.create.side_effect=TimeoutError()
        durable_jobs.run_once()
        self.assertEqual(self.mail.call_count,1)
        params=self.api.create.call_args.args[0]
        self.api.all.return_value={'payment_links':[dict(params,id='plink_found',status='created',short_url='https://rzp.io/example')]}
        public_checkout.create_link(dict(owner='form-'+req,reference=ref))
        durable_jobs.run_once()
        self.api.create.assert_called_once()
        self.assertEqual(self.mail.call_count,2)
        self.assertEqual(forms.load_form(token)['state'],'Link emailed')

    def test_email_choice_keeps_address(self):
        ask=lambda q:public_api.answer(self.sid,q)
        first=ask('Book a general bed, my email is demo@example.org')
        self.assertIn('email you a form',first['reply'])
        self.mail.assert_not_called()
        self.assertTrue(ask('email me the form')['formRequestId'])
        self.mail.assert_called_once()
        self.assertEqual(self.mail.call_args.args[0]['To'],'demo@example.org')
        self.assertIn('/book?token=',self.mail.call_args.args[0].get_content())

    def test_address_as_choice(self):
        for answer in ['demo@example.org','email the form to demo@example.org','demo at example dot org','email the form to demo at example dot org']:
            self.mail.reset_mock()
            forms.route(self.sid,'Book an appointment')
            self.assertTrue(forms.route(self.sid,answer)['formRequestId'])
            self.mail.assert_called_once()
            self.assertEqual(self.mail.call_args.args[0]['To'],'demo@example.org')

    def test_voice(self):
        ask=lambda q:public_api.answer(self.sid,q)
        self.assertEqual(ask('I want to book a general bed')['step'],'choose-mode')
        self.assertEqual(ask('here')['step'],'arrival')
        self.mail.assert_not_called()

    def test_phone(self):
        before=care.transact(lambda c:c.select('appointments').fetchall())
        for _ in range(2):
            self.assertEqual(care.transact(demo_capacity.expand),dict(doctors=20,generalBeds=20))
        self.assertEqual(care.transact(lambda c:c.select('appointments').fetchall()),before)
        ask=lambda q:public_api.answer(self.sid,q)
        self.assertEqual(ask('Book an appointment with Dr Roy')['step'],'choose-mode')
        self.assertEqual(ask('fill on my phone')['step'],'form-email')
        ref=ask('demo@example.org')['formRequestId']
        with care.connect(readonly=True) as c:
            token=c.select('booking_forms',['token'],{'id':ref}).fetchone()[0]
        info=forms.load_form(token)
        self.assertEqual(len(info['doctors']),20)
        doc=next(d for d in info['doctors'] if d['id']==info['prefill']['doctor'])
        self.assertEqual(len(doc['slots']),20)
        data=dict(name='Example Patient',mobile='9876543210',consent=True,doctor=doc['id'],arrival=doc['slots'][1])
        self.api.create.return_value={'id':'plink_fixture','short_url':'https://rzp.io/example'}
        self.assertEqual(forms.submit_form(token,data)['deliveryState'],'queued')
        self.assertTrue(forms.submit_form(token,data)['already'])
        durable_jobs.run_once()
        self.api.create.assert_called_once()
        self.assertEqual(self.mail.call_count,2)
        self.assertIn('https://rzp.io/example',self.mail.call_args.args[0].get_content())
        self.assertEqual(forms.load_form(token)['state'],'Link emailed')
        forms.create_and_email('demo@example.org','Doctor',{})
        with care.connect(readonly=True) as c:
            other=c.select('booking_forms',['token'],{'state':'Open'}).fetchone()[0]
        self.assertNotIn(data['arrival'],next(d for d in forms.load_form(other)['doctors'] if d['id']==doc['id'])['slots'])
        with self.assertRaises(ValueError):forms.submit_form(other,data)
