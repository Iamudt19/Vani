"""Gmail SMTP delivery for confirmed, pending Razorpay test deposits."""
from email.message import EmailMessage
import os
import re
import smtplib
import ssl
import threading
import time
from pathlib import Path
from dotenv import dotenv_values

import booking
import care
import checkout
import notifications

# Keep candidate addresses out of the database and out of staff logs.
pending={}
lock=threading.Lock()


def confirm_prompt(email, lang='en'):
    words = {'@':'at', '.':'dot', '_':'underscore', '-':'dash', '+':'plus', '%':'percent'}
    spelled = ', '.join(words.get(ch, ch.upper()) for ch in email)
    if lang == 'en':
        return f'I heard {spelled}. Is that correct? Say yes, or spell your email again.'
    return f'मैंने सुना {spelled}। क्या यह सही है? हाँ कहें या ईमेल दोबारा अक्षर-अक्षर बताएं।'


def confirmed(text):
    return bool(re.fullmatch(
        r"(?:yes|yeah|yep|haan?|हाँ|हां|जी हाँ|जी हां)(?:[ ,]+(?:please|correct|that['\u2019]?s correct|send it|with feedback|सही है))?",
        text.lower().strip(' .!?।,')))


_KNOWN_DOMAINS = (
    r'gmail|googlemail|yahoo|outlook|hotmail|icloud|protonmail|proton|'
    r'rediffmail|rediff|ymail|live|msn|aol|zoho|gmx|mail|example'
)
_COMMON_TLDS = r'com|in|org|net|co\.in|co\.uk|edu|gov|io|me|info'


def _normalize_email_text(text):
    lowered = text.lower().strip().rstrip('.।,!?')
    if '@' in lowered:
        local, domain = lowered.split('@', 1)
        domain = re.sub(r'\s*(?:\bdot\b|डॉट|\bperiod\b)\s*', '.', domain)
        domain = re.sub(r'\s+', '', domain)
        local = re.sub(r'\s*(?:\bdot\b|डॉट|\bperiod\b)\s*', '.', local)
        local = re.sub(r'\s*\bunderscore\b\s*', '_', local)
        local = re.sub(r'\s*\b(?:dash|hyphen)\b\s*', '-', local)
        local = re.sub(r'\s*\bplus\b\s*', '+', local)
        local = re.sub(r'\s+', '', local)
        return f'{local}@{domain}'
    # Spoken "@" variants: "at the rate (of)", "at the red/read/right", "at", "एट",
    # and common STT misfire "add" when followed by a domain name.
    lowered = re.sub(r'\s*\bat\s+(?:the\s+)?(?:rate|red|read|right)(?:\s+of)?\s*', '@', lowered)
    lowered = re.sub(
        r'\s*\badd\b\s+(?=(?:' + _KNOWN_DOMAINS + r')\b|[a-z0-9-]+\s*(?:\.|dot)\s*(?:' + _COMMON_TLDS + r')\b)',
        '@', lowered,
    )
    lowered = re.sub(r'\s*(?:\bat\b|एट)\s*', '@', lowered)
    # Missing "at" before a well-known email provider (e.g. "udit gmail.com")
    if '@' not in lowered:
        lowered = re.sub(
            r'\s+(?=(?:' + _KNOWN_DOMAINS + r')(?:\s*(?:\.|dot|\s)\s*(?:' + _COMMON_TLDS + r'))\b)',
            '@', lowered, count=1,
        )
    # Spoken punctuation
    for word, char in [
        (r'\bdot\s*co\s*(?:dot\s*)?in\b', '.co.in'),
        (r'\bdot\s*com\b', '.com'),
        (r'\bdot\s*in\b', '.in'),
        (r'\bdot\s*org\b', '.org'),
        (r'\bdot\s*net\b', '.net'),
        (r'\bdot\b|\bperiod\b|डॉट', '.'),
        (r'\bunderscore\b|\bunder\s+score\b', '_'),
        (r'\b(?:dash|hyphen)\b', '-'),
        (r'\bplus\b', '+'),
    ]:
        lowered = re.sub(r'\s*(?:' + word + r')\s*', char, lowered, flags=re.I)
    if '@' in lowered:
        local, domain = lowered.split('@', 1)
        local = re.sub(r'\s+', '', local)
        # Missing dot before TLD (e.g. "gmail com" -> "gmail.com")
        domain = re.sub(r'\b(' + _KNOWN_DOMAINS + r')\s+(co\s+in|' + _COMMON_TLDS + r')\b',
                        lambda m: m[1] + '.' + re.sub(r'\s+', '.', m[2]), domain)
        domain = re.sub(r'\s+', '', domain)
        return f'{local}@{domain}'
    return lowered


def address(text):
    if not isinstance(text,str):return
    text=text.strip().rstrip('.।,!?')
    if re.search(r'[\r\n]',text):return
    text=re.sub(r'^(?:please\s+)?(?:send(?:\s+it)?\s+to|mail(?:\s+me)?\s+at|you\s+can\s+(?:e-?mail|mail)(?:\s+me)?(?:\s+at)?|(?:my|the)\s+(?:e-?mail|gmail|mail)(?:\s+(?:id|address))?(?:\s+is|:)?|(?:e-?mail|gmail|mail)(?:\s+(?:id|address))?(?:\s+is|:)?|मेरा\s+ईमेल\s+है)\s+','',text,flags=re.I)
    text=_normalize_email_text(text)
    text=text.lower().strip().rstrip('.')
    if len(text)>254 or '..' in text:return
    if re.fullmatch(r"[a-zA-Z0-9_+%-][a-zA-Z0-9._+%-]{0,63}@(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}",text):
        if '.@' not in text:return text


def extract_email(text):
    """Extract a spoken or typed email address from inside a longer sentence."""
    if not isinstance(text, str) or not text.strip():
        return None
    # 1. Exact typed email anywhere in the sentence
    direct = re.search(
        r'(?<![\w.+%-])([a-zA-Z0-9_+%-][a-zA-Z0-9._+%-]{0,63}@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,63})\b',
        text,
    )
    if direct:
        hit = address(direct[1])
        if hit:
            return hit
    # 2. Explicit email marker ("my email is ...", "gmail id ...")
    m = re.search(r'\b(?:my\s+)?(?:e-?mail|gmail|mail)(?:\s+(?:id|address))?(?:\s+is|:)?\s+(.+)', text, re.I)
    if m:
        tail = re.split(
            r'[,;]\s*(?:and\b|my\b|i\s+am\b|i\'m\b|age\b|phone\b|mobile\b|number\b|name\b)|\s+\band\s+(?:my|the|i\s+am|i\'m|age|phone|mobile|number|name)\b|\s+\b(?:my\s+)?(?:phone|mobile|number|age)\s+(?:is\b|\d)',
            m[1], maxsplit=1, flags=re.I,
        )[0].strip()
        tail = re.sub(r'^(?:(?:me )?(?:the |a )?(?:form|link) )?(?:to|at)\s+', '', tail, flags=re.I)
        hit = address(tail)
        if hit:
            return hit
    # 2b. Full utterance itself (with optional polite prefix like "send it to ..." or "i am ..." username)
    whole = address(text)
    if whole:
        return whole
    # 3. Spoken email without an explicit "email is" marker (e.g. "udit.kumar add yahoo dot co dot in")
    spoken = re.search(
        r'([a-z0-9._+%-]+(?:\s+(?:dot|underscore|dash|hyphen|plus|period|[a-z0-9._+%-]+)){0,12}\s+'
        r'(?:at\s+(?:the\s+)?(?:rate|red|read|right)(?:\s+of)?|at|add|एट)\s+'
        r'[a-z0-9-]+(?:\s*(?:\.|dot|डॉट)\s*[a-z0-9-]+|\s+(?:' + _COMMON_TLDS + r'))+)',
        text, re.I,
    )
    if spoken:
        raw_chunk = spoken[1].strip()
        # Preserve usernames starting with "i am ..." (e.g. iamudt10@gmail.com)
        if re.match(r'^i\s+am\b', raw_chunk, re.I):
            hit = address(raw_chunk)
            if hit:
                return hit
        chunk = re.sub(r'^(?:.*?\b(?:send(?:\s+it)?|email|gmail|mail|is|and|it|to|id)\s+)', '', raw_chunk, flags=re.I)
        hit = address(chunk)
        if hit:
            return hit
        hit = address(raw_chunk)
        if hit:
            return hit
    # 4. Missing "at" before a well-known email provider (e.g. "udit gmail.com")
    bare = re.search(
        r'\b([a-z0-9][a-z0-9._+%-]{0,63})\s+((?:' + _KNOWN_DOMAINS + r')(?:\s*(?:\.|dot|\s)\s*(?:' + _COMMON_TLDS + r'))+)\b',
        text, re.I,
    )
    if bare and bare[1].lower() not in ('add', 'at', 'to', 'on', 'in', 'is', 'my', 'the', 'an', 'a', 'or', 'and', 'for', 'use', 'via', 'from', 'email', 'mail', 'gmail', 'send'):
        hit = address(bare[1] + ' ' + bare[2])
        if hit:
            return hit
    return None


def apply_email_edit(current_email, text):
    """Apply natural spoken corrections (replace/add/remove) to a candidate email.

    Examples:
    - ("msection23@gmail.com", "replace section with saksham") -> "msaksham23@gmail.com"
    - ("imudt19@gmail.com", "add a between i and m") -> "iamudt19@gmail.com"
    - ("imudit19@gmail.com", "remove i from udit") -> "imudt19@gmail.com"
    """
    base = address(current_email or '')
    if not base or not isinstance(text, str):
        return None
    low = text.lower().strip(' .!?।,')
    local, domain = base.split('@', 1)
    # 1. "replace X with Y" / "change X to Y" / "instead of X use Y"
    m = re.search(
        r'\b(?:replace|change|swap|substitute)\s+([a-z0-9._+-]+)\s+(?:with|to|for|by)\s+([a-z0-9._+-]+)\b',
        low,
    )
    if not m:
        m = re.search(r'\binstead\s+of\s+([a-z0-9._+-]+)\s+(?:use|put|write|make\s+it)\s+([a-z0-9._+-]+)\b', low)
    if m and m[1] in local:
        edited = local.replace(m[1], m[2], 1) + '@' + domain
        return address(edited)
    # 2. "add X between Y and Z"
    m = re.search(r'\b(?:add|put|insert)\s+([a-z0-9._+-]+)\s+(?:in\s+)?between\s+([a-z0-9._+-]+)\s+and\s+([a-z0-9._+-]+)\b', low)
    if m:
        ins, left, right = m[1], m[2], m[3]
        pair = left + right
        if pair in local:
            return address(local.replace(pair, left + ins + right, 1) + '@' + domain)
    # 3. "add X before Y" / "add X after Y"
    m = re.search(r'\b(?:add|put|insert)\s+([a-z0-9._+-]+)\s+(before|after)\s+([a-z0-9._+-]+)\b', low)
    if m:
        ins, pos, anchor = m[1], m[2], m[3]
        if anchor in local:
            repl = (ins + anchor) if pos == 'before' else (anchor + ins)
            return address(local.replace(anchor, repl, 1) + '@' + domain)
    # 4. "remove X from WORD" (e.g. "remove i from udit")
    m = re.search(r'\b(?:remove|delete|drop)\s+(?:the\s+)?([a-z0-9._+-]+)\s+from\s+([a-z0-9._+-]+)\b', low)
    if m and m[2] in local and m[1] in m[2]:
        fixed_word = m[2].replace(m[1], '', 1)
        return address(local.replace(m[2], fixed_word, 1) + '@' + domain)
    # 5. "remove X" / "delete X"
    m = re.search(r'\b(?:remove|delete|drop)\s+(?:the\s+)?([a-z0-9._+-]+)\b', low)
    if m and m[1] not in ('it', 'email', 'that', 'this', 'all', 'everything') and m[1] in local:
        return address(local.replace(m[1], '', 1) + '@' + domain)
    return None


def _setting(name):
    values=dotenv_values(Path(__file__).resolve().parents[2]/'.env')
    return (os.environ[name] if name in os.environ else values.get(name) or '').strip()


def settings():
    # Read local changes at booking time so initial setup doesn't interrupt a call.
    return _setting('GMAIL_ADDRESS'),_setting('GMAIL_APP_PASSWORD').replace(' ','')


def oauth_settings():
    return (_setting('GMAIL_CLIENT_ID'),_setting('GMAIL_CLIENT_SECRET'),_setting('GMAIL_REFRESH_TOKEN'))


def configured():
    sender,password=settings()
    cid,csecret,rtoken=oauth_settings()
    if os.getenv('RENDER') or rtoken:
        return bool(address(sender) and cid and csecret and rtoken)
    return bool(address(sender) and password)


def send(to,ref,amount,url):
    sender,password=settings()
    msg=EmailMessage()
    msg['To']=to
    msg['Subject']=f'Vani test payment link for booking {ref}'
    msg.set_content(f'Your booking reference is {ref}.\n\n'
                    f'Open Razorpay to complete your INR {amount} test deposit:\n{url}\n\n'
                    'This is a test payment. No money will be charged. '
                    'Return to your Vani call and say "Check payment status".\n'
                    'If you did not request this email, ignore it.')
    transmit(msg)


def transmit(msg):
    sender,password=settings()
    cid,csecret,rtoken=oauth_settings()
    msg['From']=sender
    if os.getenv('RENDER') or rtoken:
        import base64
        import requests
        if not configured():
            raise RuntimeError('Gmail API unavailable')
        auth=requests.post('https://oauth2.googleapis.com/token',data={
            'client_id':cid,'client_secret':csecret,
            'refresh_token':rtoken,'grant_type':'refresh_token'},timeout=8)
        auth.raise_for_status()
        response=requests.post('https://gmail.googleapis.com/gmail/v1/users/me/messages/send',
            headers={'Authorization':'Bearer '+auth.json()['access_token']},
            json={'raw':base64.urlsafe_b64encode(msg.as_bytes()).decode('ascii')},timeout=10)
        response.raise_for_status()
        if not response.json().get('id'):raise RuntimeError('Unverified Gmail submission')
        return
    with smtplib.SMTP_SSL('smtp.gmail.com',465,context=ssl.create_default_context(),timeout=10) as smtp:
        smtp.login(sender,password)
        if smtp.send_message(msg):raise smtplib.SMTPException('Recipient refused')


def clear(owner):
    with lock:pending.pop(owner,None)


def offer(owner,ref,amount,lang,email=None):
    email=address(email or '')
    with lock:
        pending[owner]=(ref,email or '',time.monotonic()+600)
    if email:
        return booking.result(confirm_prompt(email,lang)+' Say yes to send the payment link, or say pay at reception.',
                              step='email-confirm',service='Payment',emailPreview=email)
    text=(f'You can pay a deposit of {amount} rupees through a link I’ll email you, or pay at reception. Which would you prefer?'
          if lang=='en' else f'आप ईमेल लिंक से {amount} रुपये एडवांस दे सकते हैं या रिसेप्शन पर भुगतान कर सकते हैं। आप क्या पसंद करेंगे?')
    if not configured():
        text=(f'You can open a deposit link for {amount} rupees on screen, or pay at reception. Say online link or pay at reception. Email delivery is currently unavailable.'
              if lang=='en' else f'स्क्रीन पर {amount} रुपये का भुगतान लिंक खोल सकते हैं या रिसेप्शन पर भुगतान कर सकते हैं। ऑनलाइन लिंक या रिसेप्शन कहें। ईमेल अभी उपलब्ध नहीं है।')
    if notifications.whatsapp_ready() and configured() and lang=='en':
        text=f'For the {amount} rupee test deposit, say WhatsApp, email, or pay at reception. After verification we will email your booking details.'
    if configured():
        text=(f'What email address should receive the {amount} rupee payment link? You can say it or type it, or choose pay at reception.'
              if lang=='en' else f'{amount} रुपये के भुगतान लिंक के लिए ईमेल बताएं या रिसेप्शन पर भुगतान चुनें।')
    return booking.result(text,step='email' if configured() else 'payment-choice',service='Payment')


def start(owner,ref,lang):
    with lock:
        pending[owner]=(ref,None,time.monotonic()+600)
    return booking.result('What email address should I send the test payment link to? You can say it or type it. Say pay at reception if you prefer.'
                          if lang=='en' else 'टेस्ट पेमेंट लिंक किस ईमेल पर भेजूँ? ईमेल बोलें या टाइप करें। रिसेप्शन पर भुगतान करना हो तो रिसेप्शन कहें।',
                          step='email',service='Payment')


def latest(owner):
    """Recover a payment choice after restart without retaining an unconfirmed email."""
    with care.connect(readonly=True) as c:
        for (ref,) in c.select('desk_payments',['reference'],
                {'token':owner,'state':'Pending','order_id':None},order=[('_order',-1)],limit=20):
            if checkout.services.existing(c,ref,include_holds=True):
                return checkout.get(c,ref,owner)


def unavailable_link(owner,ref,lang):
    """An explicitly requested link remains usable even if email is unavailable."""
    en=lang=='en'
    try:
        result=checkout.request(owner,dict(action='link',reference=ref))
    except checkout.RazorpayAuthError:
        return booking.result('Online payment and email are unavailable. Your reservation remains unpaid; please pay at reception.'
            if en else 'ऑनलाइन भुगतान और ईमेल उपलब्ध नहीं हैं। भुगतान बाकी है; रिसेप्शन पर भुगतान करें।',
            deliveryState='unavailable',service='Payment',receptionReference=ref)
    except Exception:
        return booking.result('I could not create a payment link. No email was sent. Please use the caller panel or contact reception.'
            if en else 'भुगतान लिंक नहीं बना। ईमेल नहीं भेजा गया। रिसेप्शन से संपर्क करें।',
            deliveryState='unavailable',service='Payment')
    return booking.result('Email delivery is unavailable, so no email was sent. Open the payment link on screen, or choose pay at reception.'
        if en else 'ईमेल उपलब्ध नहीं है और भेजा नहीं गया। स्क्रीन पर भुगतान लिंक खोलें या रिसेप्शन पर भुगतान चुनें।',
        deliveryState='unavailable',service='Payment',link=result['link'],linkReference=ref,
        amount=result['amount'],bookingState=result['booking_state'],holdUntil=result['hold_until'])


def is_affirmative(value):
    """Match natural spoken confirmations without requiring exact keywords."""
    v=(value or '').strip().lower().rstrip('?.!।')
    if not v or '@' in v:return False
    if re.search(r'\b(no|not|nope|wrong|change|edit|different|cancel|stop|skip|later|reception|counter|cash)\b|नहीं|गलत|बदल|रद्द',v):
        return False
    return bool(re.search(
        r'\b(yes|yeah|yep|yup|sure|ok|okay|confirm(?:ed)?|correct|right|fine|good|great|proceed|go ahead|'
        r'send(?:\s+it)?|that(?:\'?s| is)\s+(?:right|correct|good|fine)|looks good|done|approved?|haan|ha|sahi)\b|'
        r'हाँ|हां|सही|भेज\s*दो|ठीक',
        v,
    ))


def _detect_channel(value):
    v=(value or '').lower()
    if re.search(r'\b(both|email and sms|sms and email|email and phone|phone and email|email and text|text and email|email and message)\b',v):
        return 'both'
    if re.search(r'\b(whatsapp|whats app)\b',v):
        return 'whatsapp'
    if re.search(r'\b(sms|text|message|phone number|mobile)\b',v) and not re.search(r'\b(e-?mail|gmail|mail)\b',v):
        return 'sms'
    if re.search(r'\b(e-?mail|gmail|mail)\b|ईमेल',v):
        return 'email'
    return None


def route(owner,q,lang,sid=None):
    en=lang=='en'
    value=q.strip().lower().rstrip('?.!।')
    if '@' not in value:
        value=re.sub(r'\bcounter\b','reception',value)
    with lock:
        for key,(_,_,expiry) in list(pending.items()):
            if expiry<=time.monotonic():pending.pop(key)
        current=pending.get(owner)
    reception=bool(re.search(r"^(?:pay )?(?:at )?(?:the )?reception$|(?:pay|payment|cash).*\breception\b|^cash$|^pay later$|रिसेप्शन|reception par",value)) and '@' not in value
    if reception and not re.search(r'\b(can|could|how|already|paid|not|never)\b',value):
        with care.connect() as c:
            row=c.select('desk_payments', ['reference'], where={'token': {'$eq': owner}}, order=[('_order', -1)], limit=1).fetchone()
            if row:
                ref=current[0] if current else row[0]
                if not checkout.services.existing(c,ref):
                    if checkout.services.existing(c,ref,include_holds=True):
                        return booking.result('Check the online payment status before changing payment method.')
                    clear(owner)
                    return booking.result('That reservation is no longer active. Please choose a new available slot or contact reception.'
                        if en else 'यह बुकिंग सक्रिय नहीं है। नया उपलब्ध समय चुनें या रिसेप्शन से संपर्क करें।',
                        service='Payment')
                selected=c.update('desk_payments', {'preference': 'Reception', 'booking_state': 'pay_at_counter', 'hold_until': None}, {'$and': [{'$and': [{'reference': {'$eq': ref}}, {'token': {'$eq': owner}}]}, {'state': {'$eq': 'Pending'}}]}).rowcount
                if selected:
                    clear(owner)
                    return booking.result('Of course. Your booking is confirmed. You can pay at reception when you arrive.' if en else 'ठीक है। आपकी बुकिंग पक्की है। आप आने पर रिसेप्शन पर भुगतान कर सकते हैं।',receptionReference=ref)
        return
    if not current:
        chosen=_detect_channel(value)
        candidate=address(q)
        resume_confirm=is_affirmative(value)
        if not chosen and not candidate and not resume_confirm:return
        payment=latest(owner)
        if not payment:
            if resume_confirm:return
            return booking.result('There is no pending link for this call.' if en else 'इस कॉल का कोई बकाया लिंक नहीं है।')
        if resume_confirm and (payment.get('notify_email') or payment.get('preference')=='Reception'):
            return  # a bare yes after an already completed choice is not fresh consent
        if not configured():return unavailable_link(owner,payment['reference'],lang)
        if not candidate:return start(owner,payment['reference'],lang)
        current=(payment['reference'],None,time.monotonic()+600)
        with lock:pending[owner]=current
    ref,to,expiry=current
    chosen=_detect_channel(value)
    if (not to or (isinstance(to,tuple) and not to[2])) and chosen and '@' not in value and not re.search(r'\s(at|एट)\s',value):
        if chosen=='email':
            if not configured():return unavailable_link(owner,ref,lang)
            return start(owner,ref,lang)
        if chosen=='sms':
            if not sid:
                return booking.result('SMS needs a verified mobile session. Choose email link or pay at reception.')
            with care.connect() as c:
                active=checkout.services.existing(c,ref,include_holds=True)
                if not active or not checkout.delivery.verified(c,sid,active['mobile']):
                    return booking.result('SMS needs a verified mobile. Choose email link or pay at reception.')
            try:
                checkout.link_sms(owner,sid,ref)
                with care.connect() as c:
                    link=c.select('desk_payments',['link_url','amount'],where={'reference':ref,'token':owner}).fetchone()
                return booking.result('I’ve sent the payment link by SMS only. When you’re ready, ask me to check payment status.' if en else 'पेमेंट लिंक एसएमएस से भेज दिया है।',
                                      link=link[0] if link else None,linkReference=ref,amount=link[1] if link else None,deliveryState='queued')
            except Exception:
                return booking.result('SMS delivery could not be confirmed. Choose email link or pay at reception.')
        if chosen=='both':
            if not configured():return unavailable_link(owner,ref,lang)
            if not sid:
                return booking.result('SMS needs a verified mobile. Choose email link or pay at reception.')
            with care.connect() as c:
                active=checkout.services.existing(c,ref,include_holds=True)
                if not active or not checkout.delivery.verified(c,sid,active['mobile']):
                    return booking.result('SMS needs a verified mobile. Choose email link or pay at reception.')
            with lock:pending[owner]=(ref,('both',active['mobile'],None),expiry)
            return booking.result('What email address should receive the payment link along with SMS?' if en else 'एसएमएस के साथ पेमेंट लिंक किस ईमेल पर भेजूँ?',step='email',service='Payment')
        if not sid or not notifications.whatsapp_ready():
            return booking.result('WhatsApp is unavailable. Say email link or pay at reception.')
        with care.connect() as c:
            active=checkout.services.existing(c,ref)
            if not active or not checkout.delivery.verified(c,sid,active['mobile']):
                return booking.result('WhatsApp needs a verified mobile. Say email link or pay at reception.')
        with lock:pending[owner]=(ref,('whatsapp',active['mobile'],None),expiry)
        return booking.result('What email should receive the confirmation after payment?',step='email',service='Payment')
    via_mode=to[0] if isinstance(to,tuple) else 'email'
    via_wa=via_mode=='whatsapp'
    via_both=via_mode=='both'
    number=to[1] if isinstance(to,tuple) else None
    if isinstance(to,tuple):
        to=to[2]
    if '@' not in value and re.search(r'payment status|paid|received.*payment|check.*payment|not.*payment|done.*payment|payment.*done|how much|भुगतान हुआ|पेमेंट स्टेटस',value):
        clear(owner)
        return
    if re.search(r'^(can|could|may) i pay.*reception',value):
        return booking.result('Yes. Would you like to pay at reception or use an email link?' if en else 'हाँ। रिसेप्शन पर भुगतान करेंगे या ईमेल लिंक चाहिए?',step='payment-choice',service='Payment')
    if value in ('skip','skip email','skip payment','no thanks','no thank you','स्किप','छोड़ो'):
        return route(owner,'pay at reception',lang)
    if value in ('cancel','stop'):
        clear(owner)
        return booking.result('Email skipped. Your booking is unchanged.' if en else 'ईमेल नहीं भेजा। बुकिंग बनी हुई है।')
    if value in ('thanks','thank you','bye','धन्यवाद'):
        clear(owner)
        return booking.result('Your booking is confirmed. You can pay when you arrive.' if en else 'बुकिंग पक्की है। आप आने पर भुगतान कर सकते हैं।')
    if not to and value in ('no','no link','no email','नहीं','nahi'):
        return route(owner,'pay at reception',lang)
    if not to and is_affirmative(value) and not chosen:
        return booking.result('Would you like the payment link by email, SMS, both, or will you pay at reception?' if en else 'ईमेल लिंक चाहिए, एसएमएस, दोनों, या रिसेप्शन पर भुगतान करेंगे?',step='payment-choice',service='Payment')
    if to and confirmed(value):
        with lock:
            if pending.pop(owner,None)!=current:return booking.result('Please request the link again.')
        if not configured():return unavailable_link(owner,ref,lang)
        delivery_state='failed'
        try:
            if via_both:
                link_res=checkout.request(owner,dict(action='link',reference=ref))
                jobs=care.transact(lambda c: notifications.queue_link(c,ref,owner,'Both',to),guards=[])
                delivery_state='queued'
                reply='I’ve queued the payment link to both your email and SMS. When you’re ready, ask me to check the payment status.' if en else 'पेमेंट लिंक ईमेल और एसएमएस दोनों पर कतार में लगा दिया है।'
                return booking.result(reply,link=link_res['link'],linkReference=ref,amount=link_res['amount'],deliveryState=delivery_state,jobs=jobs)
            channel='WhatsApp' if via_wa else 'Email'
            def deliver(amount,url):
                if via_wa:
                    notifications.whatsapp(number,amount,url)
                else:
                    send(to,ref,amount,url)
            submitted=checkout.deliver_link(owner,ref,deliver,sid if via_wa else None,contact={
                'notify_email':to,'preference':channel,
                'survey_opt_in':'yes' if 'feedback' in value else None})
            delivery_state=(submitted or {}).get('deliveryState','sent')
            reply='I’ve sent the payment link to your email. When you’re ready, you can ask me to check the payment.' if en else 'ईमेल भेज दिया है। भुगतान के बाद पेमेंट स्टेटस पूछें।'
            if delivery_state=='queued':
                reply='Your payment link email is queued. Delivery has not been confirmed yet; you can also open the link on screen.' if en else 'ईमेल कतार में है। भेजे जाने की पुष्टि नहीं हुई है। स्क्रीन पर लिंक खोल सकते हैं।'
            if via_wa:
                reply='WhatsApp accepted the test link. I will email the booking details after payment verification.'
        except smtplib.SMTPAuthenticationError:
            delivery_state='retry'
            reply='Gmail sign-in failed. Check the sender address and app password.' if en else 'जीमेल लॉगिन असफल रहा।'
        except Exception as exc:
            delivery_state='retry'
            if via_wa:
                return booking.result('WhatsApp delivery could not be confirmed. Request an email link or pay at reception.')
            if 'oauth2.googleapis.com' in str(exc) or 'gmail.googleapis.com' in str(exc) or type(exc).__name__=='HTTPError':
                reply='Gmail API rejected the request. Re-authorize GMAIL_REFRESH_TOKEN and verify GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET.' if en else 'जीमेल एपीआई प्रमाणीकरण असफल रहा।'
            else:
                reply='I could not confirm email delivery. Use the caller panel or ask to email the link again in a minute.' if en else 'ईमेल की पुष्टि नहीं हुई। फोन पैनल देखें या एक मिनट बाद कोशिश करें।'
        with care.connect() as c:
            link=c.select('desk_payments', ['link_url', 'amount'], where={'$and': [{'reference': {'$eq': ref}}, {'token': {'$eq': owner}}]}).fetchone()
        return booking.result(reply,link=link[0] if link else None,linkReference=ref,amount=link[1] if link else None,
                              deliveryState=delivery_state if link and link[0] else 'failed')
    if '@' not in q and re.search(r'\b(payment status|paid|book|appointment|beds?|staff|receptionist|reschedule)\b',value):
        clear(owner)
        return
    if to=='' and not address(q):
        return booking.result('Please say email link or pay at reception.' if en else 'ईमेल लिंक या रिसेप्शन कहें।',step='payment-choice',service='Payment')
    candidate=address(q)
    with lock:pending[owner]=(ref,(via_mode,number,candidate) if via_mode in ('whatsapp','both') else candidate,expiry)
    if candidate and en:
        destination='WhatsApp ending in '+number[-4:] if via_wa else ('email and SMS ending in '+number[-4:] if via_both else 'email')
        return booking.result(confirm_prompt(candidate,lang)+f' Say yes with feedback to also get a feedback email after delivery by {destination}.',step='email-confirm',service='Payment',emailPreview=candidate)
    if not candidate:
        return booking.result('Please type the full email address or say skip.' if en else 'पूरा ईमेल टाइप करें या स्किप कहें।',step='email',service='Payment')
    return booking.result(confirm_prompt(candidate,lang),
                          step='email-confirm',service='Payment',emailPreview=candidate)
