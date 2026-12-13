"""Exercise booking, email consent, SMTP submission and checkout reuse offline."""
import os
import pathlib
import smtplib
import sys
import tempfile
from unittest.mock import patch,MagicMock
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'server/voice'))
import booking,care,desk,checkout,payment_email


def turn(text):
    return desk.record('call','en',desk.route('call',text,'en') or booking.turn('call',text,''))


with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,GMAIL_ADDRESS='sender@example.org',
        GMAIL_APP_PASSWORD='fixture',RAZORPAY_KEY_ID='rzp_test_fixture',RAZORPAY_KEY_SECRET='fixture'):
    care.db=pathlib.Path(tmp)/'test.sqlite'
    care.setup()
    booking.setup()
    desk.setup()
    assert not payment_email.address('x@example.org\nBcc: attacker@example.com')
    assert not payment_email.address('invalid@')
    assert payment_email.address('jo dot doe at gmail dot com')=='jo.doe@gmail.com'
    api=MagicMock()
    api.payment_link.create.return_value={'id':'plink_test','short_url':'https://rzp.io/example'}
    with patch.object(checkout,'client',return_value=api),patch('smtplib.SMTP_SSL') as transport:
        for phrase in ('Book appointment with Sharma','yes','Demo Person','9876543210'):
            r=turn(phrase)
        turn(r['otp'])
        r=turn('confirm')
        ref=r['booking']
        assert r['step']=='payment-choice' and 'pay at reception' in r['reply']
        assert turn('yes')['step']=='payment-choice'
        assert turn("I'll pay at reception")['receptionReference']==ref
        assert 'pending' in turn('I have not paid yet')['reply']
        with care.connect() as c:
            saved=checkout.get(c,ref,desk.token('call'))
            assert saved['preference']=='Reception' and saved['state']=='Pending'
        assert not transport.called and not api.payment_link.create.called
        assert turn('email me a payment link')['step']=='email'
        assert turn('garbage')['step']=='email'
        assert turn('wrong@example.org')['step']=='email-confirm'
        assert turn('jo dot doe at gmail dot com')['emailPreview']=='jo.doe@gmail.com'
        assert not transport.called and not api.payment_link.create.called
        assert not desk.route('another-call','yes','en')
        smtp=transport.return_value.__enter__.return_value
        smtp.send_message.return_value={}
        answer=turn('yes')
        assert 'sent the payment link' in answer['reply'] and answer['link']=='https://rzp.io/example'
        assert transport.call_args.args==('smtp.gmail.com',465)
        msg=smtp.send_message.call_args.args[0]
        assert msg['To']=='jo.doe@gmail.com' and ref in msg['Subject']
        assert answer['link'] in msg.get_content() and '500' in msg.get_content()
        assert 'Demo Person' not in str(msg)
        assert not desk.route('call','yes','en')
        assert turn('email payment link')['step']=='email'
        turn('skip')
        assert smtp.send_message.call_count==1
        with care.connect() as c:
            assert checkout.get(c,ref,desk.token('call'))['state']=='Pending'
        assert api.payment_link.create.call_count==1
        api.payment_link.fetch.return_value=dict(api.payment_link.create.call_args.args[0],id='plink_test',status='created')
        with care.connect() as c:
            c.execute("UPDATE desk_payments SET sent_at=0 WHERE reference=?",(ref,))
        smtp.login.side_effect=smtplib.SMTPAuthenticationError(535,b'bad password')
        turn('email payment link')
        turn('demo@example.org')
        failed=turn('yes')
        assert 'sign-in failed' in failed['reply'] and failed['link']==answer['link']
        assert api.payment_link.create.call_count==1 and smtp.send_message.call_count==1
        with care.connect() as c:
            assert checkout.get(c,ref,desk.token('call'))['state']=='Pending'
            assert c.execute('SELECT status FROM appointments WHERE id=?',(ref,)).fetchone()==('Confirmed',)
        print('Payment email tests passed')

        for lang in ('en','hi','hinglish'):
            sid='bed-'+lang
            def bed(q):
                return desk.record(sid,lang,desk.route(sid,q,lang) or booking.turn(sid,q,'',lang))
            for q in ('book a private bed','tomorrow at 10 am','two days','Test Caller','30'):
                r=bed(q)
            assert r['step']=='mobile' and 'fictional' not in r['reply'] and 'काल्पनिक' not in r['reply']
            code=bed('9876543210')['otp']
            review=bed(code)
            assert 'payable at reception' not in review['reply']
            confirmed=bed('confirm')
            assert confirmed['step']=='payment-choice' and ('link' in confirmed['reply'] or 'लिंक' in confirmed['reply'])
            result=bed('pay at reception' if lang=='en' else 'रिसेप्शन पर भुगतान')
            assert result['receptionReference']==confirmed['booking']
            assert not bed('payment status').get('paidReference')
            with care.connect() as c:
                assert checkout.get(c,confirmed['booking'],desk.token(sid))['state']=='Pending'
                c.execute("UPDATE bookings SET status='Cancelled' WHERE id=?",(confirmed['booking'],))
        assert smtp.send_message.call_count==1
        print('Bed payment choices passed in all three languages')
