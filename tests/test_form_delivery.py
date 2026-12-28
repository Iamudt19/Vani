import os,sys,time,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'server/voice'),str(root)]
import email_lookup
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
        self.addCleanup(email_lookup.clear,self.sid)
        self.enterContext(patch.dict(email_lookup._recent,clear=True))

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
        self.assertIn('D, E, M, O, at',ask('email me the form')['reply'])
        self.mail.assert_not_called()
        self.assertTrue(ask('yes')['formRequestId'])
        self.mail.assert_called_once()
        self.assertEqual(self.mail.call_args.args[0]['To'],'demo@example.org')
        self.assertIn('/book?token=',self.mail.call_args.args[0].get_content())

    def test_address_as_choice(self):
        for answer in ['demo@example.org','email the form to demo@example.org','demo at example dot org','email the form to demo at example dot org']:
            self.mail.reset_mock()
            forms.route(self.sid,'Book an appointment')
            self.assertEqual(forms.route(self.sid,answer)['step'],'email-confirm')
            self.mail.assert_not_called()
            self.assertTrue(forms.route(self.sid,'yes')['formRequestId'])
            self.mail.assert_called_once()
            self.assertEqual(self.mail.call_args.args[0]['To'],'demo@example.org')

    def test_correct_email(self):
        ask=lambda q:public_api.answer(self.sid,q)
        ask('Book an appointment')
        ask('wrong@example.org')
        self.assertEqual(ask('no')['step'],'form-email')
        self.assertEqual(ask('yes')['step'],'form-email')
        self.assertEqual(ask('j o e at example dot org')['emailPreview'],'joe@example.org')
        self.assertEqual(ask('j a y @example.org')['emailPreview'],'jay@example.org')
        self.mail.assert_not_called()
        ask('हाँ')
        self.mail.assert_called_once()
        self.assertEqual(self.mail.call_args.args[0]['To'],'jay@example.org')

    def test_cancel_email(self):
        forms.route(self.sid,'Book a bed')
        self.assertIn('हाँ',forms.route(self.sid,'jo@example.org','hi')['reply'])
        forms.route(self.sid,'cancel')
        forms.route(self.sid,'yes')
        self.mail.assert_not_called()

    @patch('delivery.send')
    def test_lookup(self,sms):
        import re
        with care.connect() as c:
            c.insert('appointments',dict(id='A909',patient='Example Patient',doctor='D01',date='2030-01-01',time='09:00',status='Awaiting payment'))
            c.insert('appointment_contacts',dict(id='A909',mobile='9876543210',fee=500))
        ask=lambda q:public_api.answer(self.sid,q)
        for value in ['A909','9876543210','check my booking A909']:
            email_lookup.clear(self.sid)
            email_lookup._recent.clear()
            if not value.startswith('check'):
                self.assertIn('booking number',ask('I want to check for existing booking')['reply'])
            prompt=ask(value)
            self.assertEqual(prompt['step'],'lookup-otp')
            self.assertNotIn('Example Patient',str(prompt))
            self.assertEqual(sms.call_args.args[0],'9876543210')
            code=re.search(r'\d{6}',sms.call_args.args[1])[0]
            self.assertNotIn('Example Patient',str(ask('000000')))
            verified=ask(' '.join(code))
            self.assertTrue(verified['verified'])
            self.assertIn('Example Patient',verified['reply'])
            self.assertIn('Awaiting payment',verified['reply'])
            self.assertNotIn('9876543210',str(verified))

    @patch('delivery.send')
    def test_lookup_retry_and_cancel(self,sms):
        ask=lambda q:public_api.answer(self.sid,q)
        self.assertEqual(ask('Show my booking')['step'],'lookup-email')
        self.assertEqual(ask('A99999')['step'],'lookup-email')
        sms.assert_not_called()
        self.assertEqual(ask('9876543210')['step'],'lookup-otp')
        self.assertIn('wait',ask('resend')['reply'])
        sms.assert_called_once()
        self.assertIn('cancelled',ask('cancel')['reply'])
        self.assertFalse(email_lookup.is_active(self.sid))

    @patch('delivery.send')
    def test_new_booking_interrupts_lookup(self,sms):
        ask=lambda q:public_api.answer(self.sid,q)
        for pending,request,service in [
            (None,'I want to book a bed','Bed'),
            (None,'I want to book a doctor appointment','Doctor'),
            ('demo@example.org','Actually I need an appointment','Doctor'),
            ('9876543210','Book a general bed instead','Bed'),
            (None,'मुझे एक बेड बुक करना है','Bed'),
            (None,'mujhe doctor appointment book karna hai','Doctor'),
        ]:
            with self.subTest(request=request):
                self.assertEqual(ask('Check my booking')['step'],'lookup-email')
                if pending:
                    self.assertIn(ask(pending)['step'],('lookup-otp','email-confirm'))
                result=ask(request)
                self.assertEqual((result.get('step'),result.get('service')),('choose-mode',service))
                self.assertFalse(email_lookup.is_active(self.sid))
                self.assertNotIn(self.sid,email_lookup._sessions)
                ask('cancel')
        self.mail.assert_not_called()
        sms.assert_called_once()

    def test_switch_service_before_continuing(self):
        ask=lambda q:public_api.answer(self.sid,q)
        ask('Check my booking')
        self.assertEqual(ask('Book a bed')['service'],'Bed')
        self.assertEqual(ask('Book a doctor appointment')['service'],'Doctor')
        self.assertEqual(ask('here')['step'],'doctor')

    def test_keep_lookup_for_existing_booking(self):
        ask=lambda q:public_api.answer(self.sid,q)
        ask('Check my booking')
        for q in ["I don't want to book a bed", "I want a booking number for my doctor", "check my appointment"]:
            self.assertEqual(ask(q)['step'],'lookup-email')

    def test_lookup_by_email(self):
        ask=lambda q:public_api.answer(self.sid,q)
        ask('Check my booking')
        self.assertEqual(ask('demo@example.org')['step'],'email-confirm')
        self.mail.assert_not_called()
        self.assertEqual(ask('yes')['step'],'lookup-otp')
        self.mail.assert_called_once()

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
        self.assertEqual(ask('demo@example.org')['step'],'email-confirm')
        self.mail.assert_not_called()
        ref=ask('yes')['formRequestId']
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
