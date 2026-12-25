"""Public demo receptionist. Read schedules and keep fictional choices per call."""
import datetime as dt
import re
import threading
import time
from collections import OrderedDict

import care
import services

calls = OrderedDict()
lock = threading.Lock()


def end(sid):
    with lock:
        calls.pop(sid, None)


def answer(sid, question):
    with lock:
        now = time.monotonic()
        while calls and (next(iter(calls.values()))[0] < now or len(calls) >= 1024):
            calls.popitem(last=False)
        state = calls.pop(sid, (0, {}))[1] if sid else {}
        with care.connect(readonly=True) as c:
            reply = respond(c, state, question)
        if sid and state:
            calls[sid] = (now + 900, state)
    return dict(reply=reply, topic='directory', source='CarePlus demo')


def respond(c, state, question):
    q = re.sub(r'[?!.,]', '', question.lower()).strip()
    if re.search(r'\b(chest pain|cannot breathe|can.t breathe|unconscious|severe bleeding)\b', q):
        state.clear()
        return 'Please call 112 now for emergency help in India. This demo cannot dispatch an ambulance.'
    if q in ('stop','cancel','start over','never mind','forget it','no thanks'):
        state.clear()
        return 'I’ve cleared this enquiry. How else can I help?'
    if re.search(r'\b(cancel|reschedule|existing|my appointment|my booking|a\s*0?\d+|e\s*0?\d+)\b', q):
        return 'For an existing booking, please contact reception to verify your details. I can check new appointment times here.'
    if re.search(r'\b(breakfast|kitchen|cafeteria|canteen|parking|wheelchair|documents|bring|reach|directions)\b',q):
        for pattern, key in [('breakfast|kitchen|cafeteria|canteen','Cafeteria'),
                             ('parking','Parking'),('wheelchair','Wheelchairs'),
                             ('documents|bring','Registration documents'),('reach|directions','Directions')]:
            if re.search(pattern,q):
                row=c.select('hospital',['value'],{'detail':key}).fetchone()
                if row:
                    return row[0]
                return 'I don’t have those details yet. Please check with reception.'
    if re.search(r'\b(hospital name|which hospital|your name|who is this|care plus|your sp plus)\b',q):
        return care.answer('hello',readonly=True,connection=c,public=True)['reply']

    if state and q in ('hello','hi','are you there','can you hear me'):
        return 'Yes, I can hear you. '+state.get('prompt','Which specialty do you need?')
    docs=c.select('doctors',None,order=[('id',1)]).fetchall()
    doctor=care.match_doctor(docs,q)
    day=care.date_for(q)
    if 'day after tomorrow' in q:
        day=care.now().date()+dt.timedelta(days=2)
    booking=bool(re.search(r'\b(appointment|appoint ment|consultation|see a doctor|book a doctor|meet a doctor|slot)\b',q))
    if re.search(r'\b(lab|blood test|bed|ambulance|mri|xray|x-ray|ecg)\b',q) and not doctor:
        if re.search(r'\b(book|reserve|schedule)\b',q):
            return 'Reception handles that reservation. I can check prices or department hours. What would you like to know?'
        return care.answer(q,readonly=True,connection=c,public=True)['reply']
    if not state and not booking and not doctor and not (day and 'doctor' in q):
        if re.search(r'\b(hello|hi|hey|namaste)\b',q):
            return 'Hello, this is CarePlus Hospital in Patna. Would you like an appointment or hospital information?'
        if re.search(r'\b(services|tests available|what tests)\b',q):
            return 'We offer '+', '.join(r[0] for r in c.select('services',['name']))+'. Which price would you like?'
        if re.search(r'\b(hours|open|close|visitor|visiting|fees?|cost|price|registration|opd|pharmacy|address|location|icu|bed|nurses?|doctors?|emergency|billing|radiology|lab|test|how much|lunch)\b',q):
            return care.answer(q,readonly=True,connection=c,public=True)['reply']
        return 'I missed that. Are you calling about an appointment, a test price, or visiting hours?'

    if 'different doctor' in q or 'another doctor' in q:
        state.pop('doctor',None)
        state.pop('slot',None)
    if doctor:
        if state.get('doctor') != doctor[0]:
            state.pop('slot',None)
        state['doctor']=doctor[0]
    if day:
        state['day']=day
        state.pop('slot',None)
    doc=next((row for row in docs if row[0]==state.get('doctor')),None)
    if not doc:
        if re.search(r'\b(not sure|general|fever|cold|cough|regular|any doctor|anyone|general checkup)\b',q):
            return respond(c,state,'general physician')
        state['asking']=True
        when=' for '+state['day'].strftime('%A') if 'day' in state else ''
        return f'Of course. Which doctor or specialty would you like{when}? You can also say general physician.'
    name=f'Dr. {doc[1]}, our {doc[2]}'
    if 'day' not in state:
        if re.search(r'\b(earliest|next available|as soon as possible)\b',q):
            state['day']=care.now().date()
        else:
            return f'{name}, charges {doc[6]} rupees. Which day works for you?'
    target=state['day']
    resource=dict(service='Doctor',resource=doc[0])
    now=int(care.now().timestamp())
    chosen=state.get('slot')
    if chosen and q in ('yes','yes please','confirm','confirm it','book it','go ahead','okay','ok'):
        if chosen>now and services.available(c,resource,chosen):
            state.clear()
            return f'Dr. {doc[1]} is available on {services.local(chosen):%A, %d %B at %I:%M %p} IST. No appointment has been reserved in directory mode. Please contact reception to book.'
        state.pop('slot',None)
    if chosen and q in ('no','another time','later','next slot'):
        state['after']=chosen
        state.pop('slot',None)
    elif day or doctor:
        state.pop('after',None)
    if re.search(r'\b(fee|cost|price|how much)\b',q) and not booking:
        return f'Dr. {doc[1]} charges {doc[6]} rupees. Would you like to check another time?'
    if not day and not doctor and not booking and re.search('visiting|pharmacy|registration|parking|hospital hours',q):
        return care.answer(q,readonly=True,connection=c,public=True)['reply']
    if not day and not doctor and not booking and state.get('choices'):
        for index, label in enumerate(('first','second')):
            if re.search(r'\b'+label+r'\b',q) or q==str(index+1):
                if index<len(state['choices']):
                    return respond(c,state,services.local(state['choices'][index]).strftime('%I:%M %p'))
                return 'I only have one opening. Would you like another day?'
    requested=care.hour(q.replace('a m','am').replace('p m','pm'))
    if requested is None:
        match=re.fullmatch(r'(?:at )?(\d{1,2})(?::(00|30))?',q)
        if match and 1<=int(match[1])<=12:
            h=int(match[1])
            requested=h+(12 if h<doc[4] and h<12 else 0)+int(match[2] or 0)/60
    if requested is not None:
        state.pop('after',None)
    if requested is None and not day and not doctor and not booking and not state.get('after') and state.get('choices'):
        return 'I missed the time. '+state.get('prompt','Which time would you like?')
    for offset in range(8):
        date=target+dt.timedelta(days=offset)
        if str(date.weekday()) not in doc[3]:
            continue
        slots=[]
        for minute in range(doc[4]*60,doc[5]*60,30):
            t=services.epoch(str(date),f'{minute//60:02}:{minute%60:02}')
            if t>max(now,state.get('after',0)) and services.available(c,resource,t):
                slots.append(t)
                if len(slots)==2 and requested is None:
                    break
        if not slots:
            continue
        state['day']=date
        prefix=f'Dr. {doc[1]} has no openings on {target:%A}. ' if offset else ''
        label=f'{date:%A, %d %B}'
        if requested is not None and not offset:
            slot=next((t for t in slots if services.local(t).hour+services.local(t).minute/60==requested),None)
            if slot:
                state['slot']=slot
                return f'Confirm a demo appointment with Dr. {doc[1]} on {label} at {services.local(slot):%I:%M %p} IST for {doc[6]} rupees?'
            prefix='That time is unavailable. '
        state['choices']=slots[:2]
        state.pop('slot',None)
        times=' or '.join(f'{services.local(t):%I:%M %p}' for t in slots[:2])
        state['prompt']=f'Dr. {doc[1]} is free on {label} at {times}. Which time works for you?'
        return prefix+state['prompt']
    return f'I can’t find an opening for Dr. {doc[1]} this week. Would you like a different doctor?'

