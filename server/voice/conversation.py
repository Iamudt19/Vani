"""Conversation controls around the validated booking workflows."""
import json
import re

import care
import language
import services
import labs

YES = ('yes', 'yes please', 'okay', 'ok', 'sure', 'continue', 'resume', 'go ahead')
PAUSE = ('pause', 'pause booking', 'pause the booking', 'hold on', 'wait', 'रुकिए', 'ruko')
RESUME = ('continue booking', 'resume booking', 'resume my booking', 'continue with my booking',
          'जारी रखें', 'continue karo', 'resume karo')
STOP = ('forget it', 'forget that', 'cancel this', 'stop booking', 'never mind', 'छोड़ो')
INFO = re.compile(r'\b(how many|how much|who|where|when|what|which|vacant|vacancy|occupied|'
                  r'available|availability|fee|cost|charges?|price|timings?|hours|open|closed|'
                  r'कौन|किस|konsa|kaunsa|kahan|kab|कब|कहाँ)\b|^(are there|is there|do you have|tell me|can you tell|is doctor|could you tell|do you know|is it|can i ask|can i see|can i find|i was wondering|are you|does the|could i ask|is there|have you|do we|would you|any|is anyone|can you|could you) ')
ACTION = re.compile(r'\b(book|reserve|schedule|arrange|need|want|make|get|cancel|reschedule)\b')


def target(q):
    if re.search(r"^(how many|how much|what|which|when|where|is there|are there|do you have) ",q):
        return
    if not ACTION.search(q) or re.search(r"\b(dont|don't|do not|never|not)\b", q):
        return
    if re.search(r'\b(cancel|reschedule)\b', q) and re.search('booking|reservation|appointment|trip|lab|bed|ambulance', q):
        return 'Manage'
    if 'ambulance' in q:
        return 'Ambulance'
    if re.search(r'\b(bed|room)\b', q):
        return 'Bed'
    if 'lab' in q or 'test' in q or labs.identify(q):
        return 'Lab'
    if re.search(r'\b(doctor|appointment|specialist)\b', q):
        return 'Doctor'


def save(c, sid, d):
    # A detour must never extend a reservation or verification deadline.
    c.update('booking_calls', {'state': json.dumps(d)}, {'session': {'$eq': sid}})


def respond(c, sid, d, text, topic='', source='CarePlus'):
    save(c, sid, d)
    return dict(reply=text, step=d['step'], service=d.get('service','Bed'),
                holdUntil=d.get('expires'), topic=topic, source=source, localized=True)


def prompt(d, lang):
    p = d.get('prompt', 'Please continue your booking.')
    return language.translate(dict(reply=p, step=d['step']), lang)['reply']


def control(c, sid, d, q, lang, info):
    """Return a reply or pass the utterance on to the appropriate workflow."""
    import booking
    def say(en, hi):
        return respond(c, sid, d, en if lang == 'en' else hi)

    service = d.get('service', 'Bed')
    approved=False
    if d.get('switch'):
        if q in YES:
            q = d.pop('switch')
            approved=True
        elif q in ('no','stop','cancel','no thanks'):
            d.pop('switch')
            return respond(c, sid, d, prompt(d,lang))
        else:
            d.pop('switch')
    if q in ('uh','um','hmm','huh','hello hello','sorry','pardon','what','what was that') or re.search(r'\b(voice|audio|background|music|song|gana|गाना|आवाज़)\b', q):
        missed=d.get('missed',0)+1
        d['missed']=missed
        if missed>1:
            return say('I may be hearing background speech. You can type your answer or say resume.',
                       'शायद पीछे की आवाज़ आ रही है। जवाब टाइप करें या जारी रखें बोलें।')
        return say('I may have misheard you. '+prompt(d,lang),'शायद मैंने गलत सुना। '+prompt(d,lang))
    d.pop('missed',None)
    if info:
        d['paused'] = True
        text = language.translate(info, lang)['reply']
        suffix = ' Continue your booking?' if lang == 'en' else ' बुकिंग जारी रखें?'
        return respond(c,sid,d,text+suffix,info['topic'],info['source'])
    if q in PAUSE:
        d['paused'] = True
        return say('Paused. Say resume when ready. The original time limit still applies.',
                   'ठीक है। समय सीमा वही रहेगी। तैयार होने पर जारी रखें बोलें।')
    if q in RESUME or q in ('resume','continue') or (d.get('paused') and q in YES):
        d.pop('paused',None)
        return respond(c,sid,d,prompt(d,lang))
    if d.get('paused') and q in ('no','no thanks'):
        return say('Still paused. Say resume or cancel.', 'बुकिंग रुकी है। जारी रखें या रद्द बोलें।')
    if q in STOP or q in ('cancel','stop','cancel booking','no thanks','no'):
        return (d, 'cancel')
    d.pop('paused',None)
    # A new date is a booking correction even while collecting identity fields.
    # Validate it against the same resource before changing the draft; keep the
    # pending question and all already collected details.
    if (service in ('Doctor', 'Lab') and d.get('action', 'book') == 'book'
            and d.get('resource') and d.get('start') and d['step'] in ('name', 'mobile')
            and not INFO.search(q)):
        requested = booking.parse_arrival(q)
        if requested is not None:
            checked = dict(d)
            if not services.available(c, checked, requested):
                text = 'That time is unavailable. Your current selection is unchanged. '+prompt(d,lang)
                return respond(c, sid, d, language.translate({'reply': text}, lang)['reply'])
            d['start'] = requested
            d.pop('offer', None)
            d['prompt'] = (f"{d['label']} at {services.when(requested)}. "
                           + ("What is the patient's full name?" if d['step'] == 'name'
                              else "What's your 10-digit mobile number?"))
            return respond(c, sid, d, language.translate({'reply': d['prompt']}, lang)['reply'])
    new = target(q)
    if new and new != service:
        if d.get('id') and not approved:
            d['switch']=q
            return say('Switching will release your temporary bed hold. Switch now?',
                       'बदलने से बेड का होल्ड हट जाएगा। बदलना है?')
        booking.cancel(c,sid)
        return (None,q)
    if d['step'] == 'time' and d.get('offer') and q in ('book it', 'reserve it', 'schedule it'):
        return (d, 'yes')
    if re.fullmatch(r'(can i|may i|i want to|please)?\s*(book|reserve)( it)?',q) or new == service and q in ('book a bed','book an appointment'):
        return say('Yes. '+prompt(d,lang),'हाँ। '+prompt(d,lang))
    if re.search(r'\b(change|correct|actually|instead|i meant|make it|sorry)\b', q) and d.get('action','book')=='book':
        if service=='Bed' and any(re.search(r'\b'+k.lower()+r'\b',q) for k in booking.KINDS):
            return (d,'change bed to '+q)
        if 'name' in q and 'name' in d:
            d['step']='name'
            q=re.sub('^.*?name(?: is| to)? *', '', q)
        elif 'mobile' in q and 'mobile' in d:
            d.pop('mobile')
            d['step']='mobile'
            q=re.sub('^.*?mobile (?:number )?(?:is |to )?', '', q)
        elif service=='Bed' and 'age' in q and 'age' in d:
            d['step']='age'
            q=re.sub('^.*?age (?:is |to )?', '', q)
        elif service=='Doctor' and services.identify(c,q):
            d['step']='doctor'
            d.pop('offer',None)
        elif service=='Lab' and labs.identify(q):
            d['step']='test'
            d.pop('offer',None)
        elif service=='Bed' and d['step']=='days' and booking.parse_arrival(q):
            d['arrival']=booking.parse_arrival(q)
            return say('Arrival changed. How many days?', 'आने का समय बदल गया। कितने दिन?')
        elif service=='Bed' and d.get('id') and (booking.parse_arrival(q) or re.search(r'\b\d+ days?\b',q)):
            updated=d.copy()
            days=re.search(r'\b(\d+) days?\b',q)
            if days:
                updated['days']=int(days[1])
            if booking.parse_arrival(q):
                updated['arrival']=booking.parse_arrival(q)
            if not 1<=updated['days']<=30 or not booking.allocate(c,sid,updated):
                return say('That stay is unavailable. Your original hold remains.', 'यह समय उपलब्ध नहीं है। पिछला होल्ड बना हुआ है।')
            d.update(updated)
            d['prompt']=booking.prompt(d)
            return say('Stay updated. '+prompt(d,lang),'समय बदल गया। '+prompt(d,lang))
        elif service!='Bed' and d.get('resource') and booking.parse_arrival(q):
            d['step']='time'
        q=re.sub(r'^(actually|sorry|i meant|make it) ', '', q)
    if d['step'] in ('name','pickup','destination') and (q in YES or q in ('confirm','yes confirm','book it','no idea') or re.match(r'^(i want|i need|can i|do i|please|how|why|tell|book|change|cancel|sorry)\b',q)):
        return say('I didn’t get that. '+prompt(d,lang),'मुझे समझ नहीं आया। '+prompt(d,lang))
    return (d,q)


def remember(d,text):
    """Escalate repeated failed attempts without advancing a field."""
    prior=d.get('last_step')
    step=d['step']
    tries=d.get('tries',0)+1 if prior==step else 0
    d.update(last_step=step,tries=tries,prompt=text)
    if not tries or step in ('confirm','otp','mobile','time') or 'hold' in text.lower():
        return text
    if tries==1:
        return "I didn't catch that. "+text
    if tries%2==0:
        return 'You can type your answer, ask another question, or say cancel.'
    return 'Let’s try again. '+text
