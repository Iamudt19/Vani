"""Sandbox integration tests with isolated SQLite and no outbound requests."""
import hashlib
import hmac
import os
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import MagicMock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'server/voice'))
import booking,care,desk,checkout,delivery


def rejected(f):
    try:f()
    except (KeyError,ValueError):return
    raise AssertionError('expected rejection')


def ask(sid,q,sms=True):
    mode=delivery.bind(sid,sms)
    result=desk.route(sid,q,'en')
    if not result:
        result=booking.turn(sid,q,'')
        if mode:delivery.notify(sid,result,'en')
    if mode:assert 'otp' not in result
    return desk.record(sid,'en',result)


def begin(sid,sms=True):
    for q in ('Book appointment with Sharma','yes','Example Caller','9876543210'):
        r=ask(sid,q,sms)
    return r


def run():
    care.setup()
    booking.setup()
    desk.setup()
    desk.setup()
    sid='sms-call'
    api=MagicMock()
    with patch.object(delivery,'send',return_value='SMtest') as send,patch.object(checkout,'client',return_value=api):
        assert begin(sid)['step']=='otp'
        number,body=send.call_args.args
        assert number=='9876543210'
        code=re.search(r'\d{6}',body)[0]
        assert code not in str(ask(sid,'resend code',False))
        assert send.call_count==1
        assert ask(sid,'000000')['step']=='otp'
        assert ask(sid,code)['step']=='confirm'
        api.payment_link.create.return_value=dict(id='plink_test',short_url='https://rzp.io/pay')
        r=ask(sid,'confirm')
        assert r['link'] and send.call_count==2 and 'rzp.io/pay' in send.call_args.args[1]
        ref=r['booking']
        rejected(lambda:desk.payment(sid,dict(action='order',reference=ref)))
        rejected(lambda:desk.payment(sid,dict(action='sandbox',reference=ref)))
        link=dict(api.payment_link.create.call_args.args[0],id='plink_test',status='created')
        api.payment_link.fetch.return_value=link
        assert 'pending' in ask(sid,'I paid')['reply'].lower()
        assert not desk.payment(sid,dict(action='status',reference=ref))['paid']
        link.update(status='paid',amount_paid=50000,payments=[dict(amount=50000,status='captured',payment_id='pay_link')])
        api.payment.fetch.return_value=dict(id='pay_link',amount=50000,currency='INR',order_id='order_link',status='captured',captured=True)
        receipt=ask(sid,'verify payment')
        assert receipt['paidReference']==ref
        assert receipt['reply']==f'{ref}. Your test deposit of 500 rupees has been verified.'
        for lang in ('hi','hinglish'):
            message=desk.payment_question(sid,'payment status',lang)['reply']
            assert '500' in message and 'असली पैसे' not in message
        with care.connect() as c:
            assert c.execute('select state,payment_id from desk_payments where reference=?',(ref,)).fetchone()==('Test paid','pay_link')
        assert 'no deposit' in ask('other','payment status')['reply']
        sid='standard'
        code=begin(sid,False)['otp']
        ask(sid,code,False)
        ref=ask(sid,'confirm',False)['booking']
        def pay(action,**kw):return desk.payment(sid,dict(reference=ref,action=action,**kw))
        with patch.object(checkout,'create_razorpay_order',return_value=dict(order_id='order_std',amount=50000,currency='INR')) as create:
            rejected(lambda:pay('order',amount=99))
            rejected(lambda:pay('order',amount=50100))
            assert pay('order')==pay('order')
            assert create.call_count==1
        rejected(lambda:pay('verify'))
        sig=hmac.new(os.environ['RAZORPAY_KEY_SECRET'].encode(),b'order_std|pay_standard',hashlib.sha256).hexdigest()
        data=dict(razorpay_order_id='order_std',razorpay_payment_id='pay_standard',razorpay_signature=sig)
        for bad in [dict(razorpay_order_id='other'),dict(razorpay_signature='invalid')]:
            rejected(lambda:pay('verify',**(data|bad)))
        api.payment.fetch.return_value=dict(id='pay_standard',amount=50000,currency='INR',order_id='order_std',status='authorized',captured=False)
        assert not pay('verify',**data)['paid']
        api.payment.fetch.return_value.update(status='captured',captured=True,amount=12345)
        rejected(lambda:pay('verify',**data))
        api.payment.fetch.return_value.update(amount=50000)
        assert pay('verify',**data)['paid'] and pay('verify',**data)['paid']
        sid='upgrade'
        for q in ('book a lab test','CBC','yes','Example Caller','9876543213'):
            r=ask(sid,q,False)
        assert r['otp']
        previous=send.call_count
        r=ask(sid,'resend code',True)
        assert r['step']=='otp' and send.call_count==previous+1
        fresh=re.search(r'\d{6}',send.call_args.args[1])[0]
        assert 'otp' not in r and fresh not in str(r)
        assert ask(sid,fresh,False)['verified']
        sid='bed'
        for q in ('book a private bed','now','2 days','Example Caller','35','9876543211'):
            r=ask(sid,q)
        assert r['step']=='otp'
        for i in range(5):r=ask(sid,'000000')
        assert r['step']=='mobile'
        send.side_effect=RuntimeError()
        assert ask(sid,'9876543212')['step']=='mobile'
        assert 'limit reached' in ask(sid,'9876543212')['reply']
        failure=RuntimeError()
        failure.code=21608
        send.side_effect=failure
        result=ask(sid,'9876543214')
        assert result['step']=='mobile' and 'Twilio Console' in result['reply']
        assert 'minute' not in result['reply'] and 'otp' not in result
        with patch.dict(os.environ,TWILIO_VERIFY_SERVICE_SID='VAfixture'),patch.object(delivery,'verify_service') as factory:
            verify=factory.return_value
            verify.verifications.create.return_value=MagicMock(status='pending',sid='VEtest')
            check=verify.verification_checks.create
            check.return_value=MagicMock(status='pending',sid='VEtest',to='+919876543215')
            for q in ('book an appointment with Sharma','yes','Test Caller','9876543215'):
                r=ask('verify',q)
            assert r['step']=='otp' and 'otp' not in r
            verify.verifications.create.assert_called_once_with(to='+919876543215',channel='sms')
            assert ask('verify','111111')['step']=='otp'
            check.return_value.status='approved'
            assert ask('verify','222222')['verified']
            check.assert_called_with(verification_sid='VEtest',code='222222')
        print('Checkout and SMS checks passed')


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp,patch("payment_email.configured",return_value=False),patch.dict(os.environ,RAZORPAY_KEY_ID='rzp_test_fixture',
        RAZORPAY_KEY_SECRET=os.urandom(16).hex(),TWILIO_AUTH_TOKEN=os.urandom(16).hex()):
        care.db=Path(tmp)/'checkout.sqlite'
        run()
