"""SMS opt-in, rate limits and single-use challenges for the local call client."""
import hashlib
import hmac
import json
import os
import re
import secrets
import time

import care


def setup(c):
    if c.is_mongo:return
    c.executescript("""
    CREATE TABLE IF NOT EXISTS sms_calls(session TEXT PRIMARY KEY, enabled INTEGER, verified TEXT, expires INTEGER);
    CREATE TABLE IF NOT EXISTS sms_bookings(reference TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS sms_limits(recipient TEXT, at INTEGER);
    """)


def bind(sid, enabled):
    if not sid:
        return False
    def bind_session(c):
        now=int(time.time())
        c.update('sms_calls', {'expires': now+7200}, {'session': {'$eq': sid}})
        c.delete('sms_calls', {'expires': {'$lte': now}})
        c.insert('sms_calls', {'session': sid, 'enabled': int(enabled), 'verified': None, 'expires': now+7200}, ignore=True)
        # Consent can upgrade a demo call, never downgrade an SMS challenge.
        if enabled:
            c.update('sms_calls', {'enabled': 1}, {'session': {'$eq': sid}})
        return bool(c.select('sms_calls', ['enabled'], where={'session': {'$eq': sid}}).fetchone()[0])


    return care.transact(bind_session,guards=[])


def real(c,sid):
    return bool(c.select('sms_calls', ['1'], where={'$and': [{'session': {'$eq': sid}}, {'enabled': {'$eq': 1}}]}).fetchone())


def email_otp_mode():
    """Use Email OTP instead of Twilio SMS whenever Gmail delivery is configured
    (unless VANI_OTP_CHANNEL=sms explicitly opts back into SMS)."""
    if os.getenv('VANI_OTP_CHANNEL', '').strip().lower() == 'sms':
        return False
    try:
        import payment_email
        return bool(payment_email.configured())
    except Exception:
        return False


def _hmac_key():
    return (os.getenv('TWILIO_AUTH_TOKEN') or os.getenv('VANI_SESSION_SECRET') or 'vani-otp-local').encode()


def digest(sid, value):
    return hmac.new(_hmac_key(),f'{sid}|{value}'.encode(),hashlib.sha256).hexdigest()


def issue(c,sid,d):
    code=str(100000+secrets.randbelow(900000))
    if not real(c,sid):
        d['code']=code
        return code
    now=int(time.time())
    number=d['mobile']
    key=digest(sid,number)
    if email_otp_mode():
        # Zero Twilio SMS calls or SMS rate-limit consumption when verifying by Email OTP.
        c.update('sms_calls', {'verified': None}, {'session': {'$eq': sid}})
        d.pop('verification_sid',None)
        d['use_verify']=False
        d.update(code=digest(sid,code),deadline=now+300,attempts=0,recipient=key,otp_channel='email')
        return code
    target=digest('rate',number)
    c.delete('sms_limits', {'at': {'$lte': now-3600}})
    times=[r[0] for r in c.select('sms_limits',['at'],{'recipient':target})]
    count,last=len(times),max(times,default=None)
    if count>=5 or (last and now-last<60) or c.select('sms_limits', ['count(*)']).fetchone()[0]>=30:
        return None
    c.insert('sms_limits', {'recipient': target, 'at': now})
    c.update('sms_calls', {'verified': None}, {'session': {'$eq': sid}})
    d.pop('verification_sid',None)
    d['use_verify']=bool(os.getenv('TWILIO_VERIFY_SERVICE_SID'))
    if d['use_verify']:
        code=secrets.token_hex(24)  # Internal challenge nonce, never sent to the caller.
    d.update(code=digest(sid,code),deadline=now+300,attempts=0,recipient=key)
    return code


def verify_service():
    from twilio.rest import Client
    from twilio.http.http_client import TwilioHttpClient
    client=Client(os.environ['TWILIO_ACCOUNT_SID'],os.environ['TWILIO_AUTH_TOKEN'],
                  http_client=TwilioHttpClient(timeout=4))
    return client.verify.v2.services(os.environ['TWILIO_VERIFY_SERVICE_SID'])


_DIGIT_WORDS = {
    'zero':'0','oh':'0','o':'0','शून्य':'0','जीरो':'0',
    'one':'1','won':'1','एक':'1',
    'two':'2','to':'2','too':'2','दो':'2',
    'three':'3','तीन':'3',
    'four':'4','for':'4','चार':'4',
    'five':'5','पांच':'5','पाँच':'5',
    'six':'6','छह':'6','छः':'6',
    'seven':'7','सात':'7',
    'eight':'8','आठ':'8',
    'nine':'9','नौ':'9',
}


def spoken_digits(text):
    """Extract digits from typed or voice-dictated OTP / mobile phrases."""
    if not isinstance(text,str):return ''
    direct=re.sub(r'\D','',text)
    if len(direct)>=6:
        return direct
    tokens=re.findall(r'[a-zA-Z0-9\u0900-\u097F]+',text.lower())
    out=[]
    i=0
    while i<len(tokens):
        tok=tokens[i]
        if tok in ('double','triple') and i+1<len(tokens):
            count=2 if tok=='double' else 3
            nxt=tokens[i+1]
            if nxt.isdigit():
                out.extend([nxt]*count);i+=2;continue
            if nxt in _DIGIT_WORDS:
                out.extend([_DIGIT_WORDS[nxt]]*count);i+=2;continue
        if tok.isdigit():
            out.append(tok)
        elif tok in _DIGIT_WORDS:
            out.append(_DIGIT_WORDS[tok])
        i+=1
    return ''.join(out)


def approval(sid,q):
    """Check a pending challenge outside the SQLite write lock."""
    digits=spoken_digits(q)
    if len(digits)!=6 or not os.getenv('TWILIO_VERIFY_SERVICE_SID'):return
    with care.connect(readonly=True) as c:
        row=c.select('booking_calls', ['state'], where={'$and': [{'session': {'$eq': sid}}, {'expires': {'$gt': time.time()}}]}).fetchone()
    if not row:return
    d=json.loads(row[0])
    if d['step']!='otp' or not d.get('verification_sid') or d['deadline']<=time.time() or d['attempts']>=5:return
    try:
        result=verify_service().verification_checks.create(verification_sid=d['verification_sid'],code=digits)
    except Exception as exc:
        if getattr(exc,'status',None)==404:return
        raise RuntimeError('Verification unavailable') from None
    if result.status=='approved' and result.sid==d['verification_sid'] and result.to=='+91'+d['mobile']:
        return d['code']


def check(c,sid,d,q,approved=None):
    digits=spoken_digits(q)
    if 'deadline' not in d:
        return not real(c,sid) and digits==d['code']
    if time.time()>=d['deadline'] or d['attempts']>=5:
        return None
    d['attempts']+=1
    candidate=(approved or '') if d.get('use_verify') else digest(sid,digits)
    if not hmac.compare_digest(candidate,d['code']):
        return False if d['attempts']<5 else None
    c.update('sms_calls', {'verified': d['recipient']}, {'session': {'$eq': sid}})
    return True


def verified(c,sid,number):
    if not number or not real(c,sid):
        return False
    return bool(c.select('sms_calls', ['1'], where={'$and': [{'$and': [{'session': {'$eq': sid}}, {'verified': {'$eq': digest(sid,number)}}]}, {'expires': {'$gt': time.time()}}]}).fetchone())


def send(number,body):
    from twilio.rest import Client
    from twilio.http.http_client import TwilioHttpClient
    if not re.fullmatch('[6-9][0-9]{9}',number):
        raise ValueError('Invalid Indian mobile')
    client=Client(os.environ['TWILIO_ACCOUNT_SID'],os.environ['TWILIO_AUTH_TOKEN'],
                  http_client=TwilioHttpClient(timeout=4))
    msg=client.messages.create(to='+91'+number,from_=os.environ['TWILIO_PHONE_NUMBER'],body=body)
    if msg.status in ('failed','undelivered','canceled'):
        raise RuntimeError('SMS failed')
    return msg.sid


def _release_rate_limit(mobile):
    """Remove the most recent rate-limit entry when provider delivery fails."""
    if not mobile:
        return
    try:
        target=digest('rate',mobile)
        def undo(c):
            row=c.select('sms_limits',['at'],{'recipient':target},order=[('at',-1)],limit=1).fetchone()
            if row:
                c.delete('sms_limits',{'recipient':target,'at':row[0]})
        care.transact(undo,guards=[])
    except Exception:
        pass


def notify(sid,r,lang,*,async_send=False):
    """Run only after the booking transaction commits. Never return a real OTP."""
    code=r.pop('otp',None)
    en=lang=='en'
    if r.get('detour') and not code:
        if r.get('step')=='otp' and ('caller panel' in r['reply'] or 'demo code' in r['reply'] or 'simulated' in r['reply'] or 'पैनल' in r['reply']):
            r['reply']='Enter the code sent by SMS.' if en else 'एसएमएस का कोड डालें।'
        return
    if r.get('step')=='mobile':
        if r.pop('limited',False):
            r['reply']=('Verification limit reached. Wait at least a minute before retrying.' if en else 'सीमा पूरी हुई। कुछ देर बाद कोशिश करें।')
        elif (r.get('reply') or '').strip() in ('What’s your 10-digit mobile number?','What\'s your 10-digit mobile number?','Please provide the mobile number used for the booking.'):
            if email_otp_mode():
                r['reply']=('What’s your 10-digit mobile number? (I’ll send the OTP and payment link to your email, not SMS.)' if en else
                            'अपना दस अंकों का मोबाइल नंबर बताएं। (ओटीपी और पेमेंट लिंक ईमेल पर ही भेजे जाएंगे।)')
            else:
                r['reply']=('What’s your 10-digit mobile number? I’ll text you a verification code.' if en else
                            'एसएमएस के लिए अपना दस अंकों का मोबाइल नंबर बताएं।')
    if r.get('step')!='otp':
        return
    if r.get('limited'):
        r['reply']='Wait a minute before requesting a new verification code.' if en else 'नए कोड के लिए एक मिनट रुकें।'
        return
    if code and email_otp_mode():
        import booking_forms, payment_email
        from email.message import EmailMessage
        with care.connect(readonly=True) as c:
            row=c.select('booking_calls',['state'],where={'session':{'$eq':sid}}).fetchone()
            if not row or json.loads(row[0]).get('code')!=digest(sid,code):
                r.update(step='',reply='Code request expired.')
                return
            state=json.loads(row[0])
        to_email=payment_email.address(state.get('email') or '')
        if not to_email:
            # Ask for email BEFORE sending OTP — never touch Twilio SMS!
            expected_code=digest(sid,code)
            def _ask_email(c):
                cur=c.select('booking_calls',['state'],{'session':sid}).fetchone()
                if cur and json.loads(cur[0]).get('code')==expected_code:
                    sc=json.loads(cur[0])
                    sc.update(step='otp-email',prompt='What email address should I send your 6-digit verification code and payment link to?')
                    sc.pop('code',None)
                    c.update('booking_calls',{'state':json.dumps(sc)},{'session':sid})
            care.transact(_ask_email,guards=[])
            r.update(
                step='otp-email',
                reply=('Got your number. What email address should I send your 6-digit verification code and payment link to?'
                       if en else 'नंबर मिल गया। छह अंकों का ओटीपी और पेमेंट लिंक किस ईमेल पर भेजूँ?'),
            )
            return
        try:
            msg=EmailMessage()
            msg['To']=to_email
            msg['Subject']='Your Vani verification code'
            msg.set_content(
                f'Your CarePlus Hospital (Vani) verification code is: {code}\n\n'
                'This code expires in 5 minutes. Say or enter it in your active Vani call.\n'
                'After verification, your payment link will also be sent to this same email.\n'
                'If you did not request this code, ignore this email.'
            )
            payment_email.transmit(msg)
        except Exception as exc:
            import logging
            logging.warning('Email OTP send failed (%s)',type(exc).__name__)
            expected_code=digest(sid,code)
            def _revert_email(c):
                cur=c.select('booking_calls',['state'],{'session':sid}).fetchone()
                if cur and json.loads(cur[0]).get('code')==expected_code:
                    sc=json.loads(cur[0])
                    sc.update(step='otp-email',prompt='What email address should I send the code to?')
                    sc.pop('code',None)
                    c.update('booking_calls',{'state':json.dumps(sc)},{'session':sid})
            care.transact(_revert_email,guards=[])
            r.update(
                step='otp-email',
                reply=('Could not send the verification email right now. Please confirm your email address or try again in a moment.'
                       if en else 'अभी ईमेल नहीं भेजा जा सका। कृपया ईमेल दोबारा जाँचें या थोड़ी देर बाद कोशिश करें।'),
            )
            return
        masked=booking_forms.mask_email(to_email)
        r.update(
            emailPreview=to_email,
            reply=(f'I have sent a 6-digit verification code to {masked}. Say or type it within five minutes.'
                   if en else f'{masked} पर छह अंकों का कोड भेज दिया गया है। पाँच मिनट में बोलें या टाइप करें।'),
        )
        return
    if code:
        if async_send:
            # Dispatch Twilio Verify off-thread so live PSTN webhooks return well
            # under Twilio's 15-second HTTP timeout.
            import threading
            def _bg_send():
                try:
                    with care.connect(readonly=True) as c:
                        row=c.select('booking_calls',['state'],where={'session':{'$eq':sid}}).fetchone()
                        if not row or json.loads(row[0]).get('code')!=digest(sid,code):
                            return
                        state=json.loads(row[0])
                    if state.get('use_verify'):
                        challenge=verify_service().verifications.create(to='+91'+state['mobile'],channel='sms')
                        if challenge.status!='pending' or not challenge.sid:
                            raise RuntimeError()
                        expected_code=digest(sid,code)
                        def _save_vsid(c):
                            current=c.select('booking_calls',['state'],{'session':sid}).fetchone()
                            if current:
                                current_state=json.loads(current[0])
                                if current_state.get('code')==expected_code:
                                    current_state['verification_sid']=challenge.sid
                                    c.update('booking_calls',{'state':json.dumps(current_state)},{'session':sid})
                        care.transact(_save_vsid,guards=[])
                    else:
                        send(state['mobile'],f'Vani verification code: {code}. Expires in 5 minutes. Enter only in Vani. Do not share.')
                except Exception:
                    try:
                        with care.connect(readonly=True) as c:
                            row=c.select('booking_calls',['state'],{'session':sid}).fetchone()
                        st=json.loads(row[0]) if row else {}
                        _release_rate_limit(st.get('mobile'))
                        expected_code=digest(sid,code)
                        def _revert(c):
                            cur=c.select('booking_calls',['state'],{'session':sid}).fetchone()
                            if cur and json.loads(cur[0]).get('code')==expected_code:
                                sc=json.loads(cur[0])
                                sc.update(step='mobile',prompt='Repeat the mobile number.')
                                sc.pop('code',None)
                                c.update('booking_calls',{'state':json.dumps(sc)},{'session':sid})
                        care.transact(_revert,guards=[])
                    except Exception:
                        pass
            threading.Thread(target=_bg_send,daemon=True).start()
            r['reply']='Sending your verification code by SMS now. Say or dial the six-digit code when it arrives.' if en else 'एसएमएस पर छह अंकों का कोड भेजा जा रहा है। मिलते ही बोलें या कीपैड पर डालें।'
            return
        with care.connect(readonly=True) as c:
            row=c.select('booking_calls', ['state'], where={'session': {'$eq': sid}}).fetchone()
            if not row or json.loads(row[0]).get('code')!=digest(sid,code):
                r.update(step='',reply='Code request expired.')
                return
            state=json.loads(row[0])
        try:
            if state.get('use_verify'):
                challenge=verify_service().verifications.create(to='+91'+state['mobile'],channel='sms')
                if challenge.status!='pending' or not challenge.sid:raise RuntimeError()
                expected_code=digest(sid,code)
                def _save_vsid(c):
                    current=c.select('booking_calls',['state'],{'session':sid}).fetchone()
                    if current:
                        current_state=json.loads(current[0])
                        if current_state.get('code')==expected_code:
                            current_state['verification_sid']=challenge.sid
                            c.update('booking_calls',{'state':json.dumps(current_state)},{'session':sid})
                care.transact(_save_vsid,guards=[])
            else:
                send(state['mobile'],f'Vani verification code: {code}. Expires in 5 minutes. Enter only in Vani. Do not share.')
        except Exception as exc:
            import logging
            tw_code = getattr(exc, 'code', None)
            tw_status = getattr(exc, 'status', None)
            logging.warning('Twilio OTP send failed code=%s status=%s type=%s use_verify=%s',
                            tw_code, tw_status, type(exc).__name__, bool(state.get('use_verify')))
            _release_rate_limit(state.get('mobile'))
            expected_code=digest(sid,code)
            def _revert_mobile(c):
                state_copy=dict(state,step='mobile',prompt='Repeat the mobile number.')
                state_copy.pop('code',None)
                current=c.select('booking_calls',['state'],{'session':sid}).fetchone()
                if current and json.loads(current[0]).get('code')==expected_code:
                    c.update('booking_calls',{'state':json.dumps(state_copy)},{'session':sid})
            care.transact(_revert_mobile,guards=[])
            reason={
                60238:'Twilio blocked verification for this destination. Remove TWILIO_VERIFY_SERVICE_SID or check Verify permissions.',
                60203:'Too many code requests. Please wait before retrying.',
                21608:'Ask the Twilio account owner to verify this mobile number in the Twilio Console before trying again.',
                21408:'Twilio SMS is disabled for India (+91). Enable it in Messaging Geo Permissions.',
                21211:'Check the mobile number.',
                20003:'Twilio authentication failed. Check Account SID and Auth Token.',
            }.get(tw_code, f'Check Twilio trial restrictions and Geo Permissions (error {tw_code or type(exc).__name__}).')
            if not en:
                reason=('दोबारा कोशिश करने से पहले खाते के मालिक से यह मोबाइल नंबर ट्विलियो कंसोल में सत्यापित करवाएँ।'
                        if tw_code==21608 else 'नंबर और ट्विलियो खाते की सेटिंग जाँचें।')
            r.update(step='mobile', smsErrorCode=tw_code or type(exc).__name__,
                     reply=('SMS could not be sent. ' if en else 'एसएमएस नहीं भेजा गया। ')+reason+(' Would you like me to email you the booking form instead?' if en else ' क्या मैं आपको ईमेल पर बुकिंग फॉर्म भेज दूँ?'))
            return
        r['reply']='Check your SMS. You can say the six-digit code out loud or type it on the keypad within five minutes.' if en else 'पाँच मिनट में एसएमएस का छह अंकों का कोड बोलें या कीपैड पर डालें।'
    elif not r.get('detour'):
        r['reply']='Please enter the valid SMS code or say resend code.' if en else 'सही कोड डालें या resend code बोलें।'
