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
    c.executescript("""
    CREATE TABLE IF NOT EXISTS sms_calls(session TEXT PRIMARY KEY, enabled INTEGER, verified TEXT, expires INTEGER);
    CREATE TABLE IF NOT EXISTS sms_bookings(reference TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS sms_limits(recipient TEXT, at INTEGER);
    """)


def bind(sid, enabled):
    if not sid:
        return False
    with care.connect() as c:
        now=int(time.time())
        c.execute('UPDATE sms_calls SET expires=? WHERE session=?',(now+7200,sid))
        c.execute('DELETE FROM sms_calls WHERE expires<=?',(now,))
        c.execute('INSERT OR IGNORE INTO sms_calls VALUES(?,?,NULL,?)',(sid,int(enabled),now+7200))
        # Consent can upgrade a demo call, never downgrade an SMS challenge.
        if enabled:
            c.execute('UPDATE sms_calls SET enabled=1 WHERE session=?',(sid,))
        return bool(c.execute('SELECT enabled FROM sms_calls WHERE session=?',(sid,)).fetchone()[0])


def real(c,sid):
    return bool(c.execute('SELECT 1 FROM sms_calls WHERE session=? AND enabled=1',(sid,)).fetchone())


def digest(sid, value):
    return hmac.new(os.environ['TWILIO_AUTH_TOKEN'].encode(),f'{sid}|{value}'.encode(),hashlib.sha256).hexdigest()


def issue(c,sid,d):
    code=str(100000+secrets.randbelow(900000))
    if not real(c,sid):
        d['code']=code
        return code
    now=int(time.time())
    number=d['mobile']
    key=digest(sid,number)
    target=digest('rate',number)
    c.execute('DELETE FROM sms_limits WHERE at<=?',(now-3600,))
    count,last=c.execute('SELECT count(*),max(at) FROM sms_limits WHERE recipient=?',(target,)).fetchone()
    if count>=5 or (last and now-last<60) or c.execute('SELECT count(*) FROM sms_limits').fetchone()[0]>=30:
        return None
    c.execute('INSERT INTO sms_limits VALUES(?,?)',(target,now))
    c.execute('UPDATE sms_calls SET verified=NULL WHERE session=?',(sid,))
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
                  http_client=TwilioHttpClient(timeout=8))
    return client.verify.v2.services(os.environ['TWILIO_VERIFY_SERVICE_SID'])


def approval(sid,q):
    """Check a pending challenge outside the SQLite write lock."""
    digits=re.sub(r'\D','',q)
    if len(digits)!=6 or not os.getenv('TWILIO_VERIFY_SERVICE_SID'):return
    with care.connect() as c:
        row=c.execute('SELECT state FROM booking_calls WHERE session=? AND expires>?',(sid,time.time())).fetchone()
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
    digits=re.sub(r'\D','',q)
    if 'deadline' not in d:
        return not real(c,sid) and digits==d['code']
    if time.time()>=d['deadline'] or d['attempts']>=5:
        return None
    d['attempts']+=1
    candidate=(approved or '') if d.get('use_verify') else digest(sid,digits)
    if not hmac.compare_digest(candidate,d['code']):
        return False if d['attempts']<5 else None
    c.execute('UPDATE sms_calls SET verified=? WHERE session=?',(d['recipient'],sid))
    return True


def verified(c,sid,number):
    if not number or not real(c,sid):
        return False
    return bool(c.execute('SELECT 1 FROM sms_calls WHERE session=? AND verified=? AND expires>?',
                          (sid,digest(sid,number),time.time())).fetchone())


def send(number,body):
    from twilio.rest import Client
    from twilio.http.http_client import TwilioHttpClient
    if not re.fullmatch('[6-9][0-9]{9}',number):
        raise ValueError('Invalid Indian mobile')
    client=Client(os.environ['TWILIO_ACCOUNT_SID'],os.environ['TWILIO_AUTH_TOKEN'],
                  http_client=TwilioHttpClient(timeout=8))
    msg=client.messages.create(to='+91'+number,from_=os.environ['TWILIO_PHONE_NUMBER'],body=body)
    if msg.status in ('failed','undelivered','canceled'):
        raise RuntimeError('SMS failed')
    return msg.sid


def notify(sid,r,lang):
    """Run only after the booking transaction commits. Never return a real OTP."""
    code=r.pop('otp',None)
    en=lang=='en'
    if r.get('detour') and not code:
        if r.get('step')=='otp' and ('caller panel' in r['reply'] or 'demo code' in r['reply'] or 'simulated' in r['reply'] or 'पैनल' in r['reply']):
            r['reply']='Enter the code sent by SMS.' if en else 'एसएमएस का कोड डालें।'
        return
    if r.get('step')=='mobile':
        r['reply']=('What’s your 10-digit mobile number? I’ll text you a verification code.' if en else
                    'एसएमएस के लिए अपना दस अंकों का मोबाइल नंबर बताएं।')
        if r.pop('limited',False):
            r['reply']=('SMS limit reached. Wait at least a minute before retrying.' if en else 'एसएमएस सीमा पूरी हुई। कुछ देर बाद कोशिश करें।')
    if r.get('step')!='otp':
        return
    if r.get('limited'):
        r['reply']='Wait a minute before requesting a new SMS code.' if en else 'नए कोड के लिए एक मिनट रुकें।'
        return
    if code:
        with care.connect() as c:
            row=c.execute('SELECT state FROM booking_calls WHERE session=?',(sid,)).fetchone()
            if not row or json.loads(row[0]).get('code')!=digest(sid,code):
                r.update(step='',reply='Code request expired.')
                return
            state=json.loads(row[0])
        try:
            if state.get('use_verify'):
                challenge=verify_service().verifications.create(to='+91'+state['mobile'],channel='sms')
                if challenge.status!='pending' or not challenge.sid:raise RuntimeError()
                with care.connect() as c:
                    c.execute("UPDATE booking_calls SET state=json_set(state,'$.verification_sid',?) WHERE session=? AND json_extract(state,'$.code')=?",
                              (challenge.sid,sid,digest(sid,code)))
            else:
                send(state['mobile'],f'Vani verification code: {code}. Expires in 5 minutes. Enter only in Vani. Do not share.')
        except Exception as exc:
            with care.connect() as c:
                state.update(step='mobile',prompt='Repeat the mobile number.')
                state.pop('code',None)
                c.execute("UPDATE booking_calls SET state=? WHERE session=? AND json_extract(state,'$.code')=?",
                          (json.dumps(state),sid,digest(sid,code)))
            reason={
                60238:'Twilio blocked verification for this destination. Check Verify permissions.',
                60203:'Too many code requests. Please wait before retrying.',
                21608:'Ask the Twilio account owner to verify this mobile number in the Twilio Console before trying again.',
                21408:'Twilio SMS is disabled for this destination.',
                21211:'Check the mobile number.',
                20003:'Twilio authentication failed.',
            }.get(getattr(exc,'code',None),'Check Twilio trial restrictions and the number.')
            if not en:
                reason=('दोबारा कोशिश करने से पहले खाते के मालिक से यह मोबाइल नंबर ट्विलियो कंसोल में सत्यापित करवाएँ।'
                        if getattr(exc,'code',None)==21608 else 'नंबर और ट्विलियो खाते की सेटिंग जाँचें।')
            r.update(step='mobile',reply=('SMS could not be sent. ' if en else 'एसएमएस नहीं भेजा गया। ')+reason)
            return
        r['reply']='Check your SMS. Enter the six digit code on the keypad within five minutes.' if en else 'पाँच मिनट में एसएमएस का छह अंकों का कोड कीपैड पर डालें।'
    elif not r.get('detour'):
        r['reply']='Please enter the valid SMS code or say resend code.' if en else 'सही कोड डालें या resend code बोलें।'
