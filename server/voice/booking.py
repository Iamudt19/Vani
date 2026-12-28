"""Demo reservations. Allocations and transitions use a storage transaction."""
import datetime as dt
import json
import re
import delivery
import care, services, conversation, waitlist
import reminders

TTL = 600
KINDS = ('General','Private','ICU','Emergency')
ACTIVE = "('On Hold','Reserved','Pending approval','Admitted')"
ACTIVE_STATES = ['Awaiting payment','On Hold','Reserved','Pending approval','Admitted']

def setup():
    with care.connect() as c:
        if c.is_mongo: return
        services.setup(c)
        delivery.setup(c)
        reminders.setup(c)
        c.executescript("""
        CREATE TABLE IF NOT EXISTS bookings(
            id TEXT PRIMARY KEY, bed TEXT REFERENCES beds, arrival INTEGER, departure INTEGER,
            patient TEXT, age INTEGER, mobile TEXT, days INTEGER, total INTEGER, status TEXT,
            expires INTEGER, session TEXT);
        CREATE INDEX IF NOT EXISTS booking_dates ON bookings(bed,arrival,departure);
        CREATE TABLE IF NOT EXISTS booking_calls(session TEXT PRIMARY KEY, state TEXT, expires INTEGER);
        """)

def stamp():
    return int(care.now().timestamp())

def display(t):
    return dt.datetime.fromtimestamp(t,care.now().tzinfo).strftime('%d %b %Y %I:%M %p')

def expire(c, *, include_waitlist=True):
    if include_waitlist:
        waitlist.sweep(c)
    t=stamp()
    c.update('bookings', {'status': 'Expired'}, {'$or': [{'$and': [{'status': {'$eq': 'On Hold'}}, {'expires': {'$lte': t}}]}, {'$and': [{'status': {"$in": ['Reserved', 'Pending approval']}}, {'departure': {'$lte': t}}]}]})
    c.delete('booking_calls', {'expires': {'$lte': t}})

def beds(c,kind=None,at=None):
    t=stamp() if at is None else at
    active={}
    for bed,status in c.select('bookings',['bed','status'],{
        'status':{'$in':ACTIVE_STATES},'arrival':{'$lte':t},'departure':{'$gt':t},
        '$or':[{'status':{'$ne':'On Hold'}},{'expires':{'$gt':stamp()}}]}):
        active.setdefault(bed,status)
    return [(key,typ,room,rate,active.get(key,'Vacant') if physical=='Vacant' else physical)
            for key,typ,room,rate,physical in c.select('beds',where={'type':kind} if kind else {},order=[('id',1)])]

def overview(c,kind=None):
    """Show the first active or upcoming commitment separately from physical use."""
    t=stamp()
    upcoming={}
    for bed,status,start,end in c.select('bookings', ['bed', 'status', 'arrival', 'departure'], where={'$and': [{'$and': [{'status': {"$in": ['Reserved', 'Pending approval', 'On Hold','Awaiting payment']}}, {'departure': {'$gt': t}}]}, {'$or': [{'status': {'$ne': 'On Hold'}}, {'expires': {'$gt': t}}]}]}, order=[('arrival', 1), ('id', 1)]):
        upcoming.setdefault(bed,(status,display(start),display(end)))
    for key,typ,room,rate,physical in c.select('beds',where={'type':kind} if kind else {},order=[('id',1)]):
        state,start,end=upcoming.get(key,(physical,'—','—'))
        yield (key,typ,room,rate,state if physical=='Vacant' else physical,physical,start,end)

def schedule(c):
    """Each commitment has its own row, even for repeat stays in one bed."""
    inventory={row[0]:row for row in c.select('beds')}
    fields=['id','bed','patient','status','arrival','departure','expires']
    rows=c.select('bookings',fields,{'status':{'$in':ACTIVE_STATES},'$and':[
        {'$or':[{'departure':{'$gt':stamp()}},{'status':'Admitted'}]},
        {'$or':[{'status':{'$ne':'On Hold'}},{'expires':{'$gt':stamp()}}]}]},order=[('arrival',1),('id',1)])
    return [dict(zip(fields,row),type=inventory[row[1]][1],room=inventory[row[1]][2]) for row in rows]

def records(c):
    data=care.records(c)
    services.records(c,data)
    data['beds']=[data['beds'][0]+['physical','arrival','departure'],*overview(c)]
    history=[['ID','bed','status','patient','mobile','arrival','days','estimate (₹)','age','departure','hold until','payment']]
    for key,bed,status,name,mobile,start,n,total,age,end,expiry in c.select('bookings', ['id', 'bed', 'status', 'patient', 'mobile', 'arrival', 'days', 'total', 'age', 'departure', 'expires'], order=[('_order', -1)]):
        history.append([key,bed,status,name,'••••••'+mobile[-4:] if mobile else '—',display(start),n,total,age,display(end),
                        display(expiry) if status=='On Hold' else '—','At reception' if status in ('Reserved','Admitted','Discharged') else '—'])
    if c.has_table('desk_payments'):
        payments=c.select('desk_payments', ['reference', 'amount', 'state'], order=[('_order', -1)]).fetchall()
        data['payments']=[['Booking','Test deposit (₹)','Status'],*payments]
        states={ref:state for ref,_,state in payments}
        for row in history[1:]:
            if row[0] in states:row[-1]=states[row[0]]
    data['bookings']=history
    return data

def allocate(c,sid,d):
    start=d['arrival']
    end=start+d['days']*86400
    blocked={row[0] for row in c.select('bookings',['bed'],{
        'status':{'$in':ACTIVE_STATES},'arrival':{'$lt':end},'departure':{'$gt':start},'id':{'$ne':d.get('id','')}})}
    row=next((r for r in c.select('beds',['id','daily'],{'type':d['kind'],'status':'Vacant'},order=[('id',1)]) if r[0] not in blocked),None)
    if not row:
        return False
    bed,rate=row
    d.update(bed=bed,total=rate*d['days'],rate=rate)
    if 'id' in d:
        c.update('bookings', {'bed': bed, 'arrival': start, 'departure': end, 'days': d['days'], 'total': d['total']}, {'id': {'$eq': d['id']}})
    else:
        key='VAN-'+str(1001+c.select('bookings', ['count(*)']).fetchone()[0])
        d.update(id=key,expires=stamp()+TTL)
        c.insert('bookings', {'id': key, 'bed': bed, 'arrival': start, 'departure': end, 'days': d['days'], 'total': d['total'], 'status': 'On Hold', 'expires': d['expires'], 'session': sid})
    return True

def staff(action,key,time=None):
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if action in ('Reschedule','Cancel','Admit'):
            expire(c)
        if action=='Reschedule':
            old=services.existing(c,key)
            if not old or old['original']<=stamp():return 'Only future bookings can be moved here.'
            try:
                start=int(dt.datetime.strptime(time,'%Y-%m-%dT%H:%M').replace(tzinfo=care.now().tzinfo).timestamp())
            except (ValueError,TypeError):
                return 'Choose a valid date and time.'
            move=dict(old,key=key,action='reschedule',start=start)
            if start<=stamp() or not services.available(c,move,start) or not services.apply(c,move):
                return 'Unavailable. Original booking unchanged.'
            return f'{key} moved to {display(start)} IST.'
        if key.startswith(('A','TRIP-','LAB-')):
            old=services.existing(c,key)
            if not old or old['original']<=stamp(): return 'No upcoming booking found.'
            if action=='Cancel' and services.apply(c,dict(old,key=key,action='cancel')):
                return f'{key} cancelled.'
            return 'Action unavailable.'
        if action=='Cleaned':
            ok=c.update('beds', {'status': 'Vacant'}, {'$and': [{'id': {'$eq': key}}, {'status': {'$eq': 'Cleaning'}}]}).rowcount
            return 'Bed available.' if ok else 'Bed is not being cleaned.'
        if action=='Discharge':
            if not c.update('beds', {'status': 'Cleaning'}, {'$and': [{'id': {'$eq': key}}, {'status': {'$eq': 'Occupied'}}]}).rowcount:
                return 'Bed is not occupied.'
            c.update('bookings', {'status': 'Discharged'}, {'$and': [{'bed': {'$eq': key}}, {'status': {'$eq': 'Admitted'}}]})
            c.update('patients', {'bed': None}, {'bed': {'$eq': key}})
            return 'Discharged. Mark the bed cleaned when ready.'
        row=c.select('bookings', ['status', 'bed', 'patient', 'age', 'arrival', 'session'], where={'id': {'$eq': key}}).fetchone()
        if not row: return 'Reservation not found.'
        status,bed,name,age,start,sid=row
        if action=='Cancel' and status in ('On Hold','Reserved','Pending approval'):
            if status=='On Hold': c.delete('booking_calls', {'session': {'$eq': sid}})
            new='Cancelled'
        elif action=='Approve' and status=='Pending approval':
            new='Reserved'
        elif action=='Admit' and status=='Reserved':
            if start>stamp(): return 'Wait until the scheduled arrival.'
            if not c.update('beds', {'status': 'Occupied'}, {'$and': [{'id': {'$eq': bed}}, {'status': {'$eq': 'Vacant'}}]}).rowcount:
                return 'Bed unavailable. Check cleaning and occupancy.'
            c.insert('patients', {'id': 'P-'+key, 'name': name, 'age': age, 'bed': bed})
            new='Admitted'
        else: return 'That action is no longer available.'
        c.update('bookings', {'status': new}, {'id': {'$eq': key}})
        return f'{key} · {new}'

def result(text,**extra):
    return dict(reply=text,topic='beds',source='CarePlus',**extra)

def cancel(c,sid):
    if isinstance(c,_DraftOnly):
        if c.select('bookings',['1'],dict(session=sid,status='On Hold'),limit=1).fetchone():
            raise _NeedsReservationGuard
        c.delete('booking_calls',{'session':sid})
        return
    c.update('bookings', {'status': 'Cancelled'}, {'$and': [{'session': {'$eq': sid}}, {'status': {'$eq': 'On Hold'}}]})
    c.delete('booking_calls', {'session': {'$eq': sid}})

def end(sid):
    care.transact(lambda c: cancel(c,sid),guards=[])

def prompt(d):
    step=d['step']
    if step=='arrival' and d.get('arrival_date'):
        return f"What time will you arrive on {d['arrival_date']}? For example, 10 AM."
    if step=='confirm':
        return (f"{d['name']}, age {d['age']}. {d['kind']} bed {d['bed']}, {display(d['arrival'])}, "
                f"for {d['days']} days. Estimated bed charges {d['total']} rupees. "
                +('Staff approval required. ' if d['kind'] in ('ICU','Emergency') else '')+
                'Say confirm to submit or cancel to release.')
    return {
      'type':'Which bed type? General, private, ICU or emergency?',
      'arrival':'When will you arrive? Say now, or a day and time like tomorrow at 10 AM.',
      'days':'How many days, from 1 to 30?',
      'name':'What is the patient’s full name?',
      'age':'How old is the patient?',
      'mobile':'What’s your 10-digit mobile number?',
      'otp':'Please enter the six-digit code shown in the caller panel.'
    }[step]

def arrival_date(q):
    date=care.date_for(q)
    if 'day after tomorrow' in q:
        date=care.now().date()+dt.timedelta(days=2)
    match=re.search(r'\d{4}-\d\d-\d\d',q)
    if match:
        try:return dt.date.fromisoformat(match[0])
        except ValueError:return None
    return date


def parse_arrival(q,default_date=None):
    now=care.now()
    if re.search(r'\byesterday\b',q):return None
    if q in ('now','right now','immediately','today now','as soon as possible'): return stamp()
    date=arrival_date(q)
    if re.search(r'\d{4}-\d\d-\d\d',q) and date is None:
        return None
    if date is None and default_date:
        try:date=dt.date.fromisoformat(default_date)
        except (TypeError,ValueError):return None
    if not date: return None
    h=care.hour(q)
    if h is None:
        m=re.search(r'\b([01]?\d|2[0-3]):([0-5]\d)\b',q)
        if m: h=int(m[1])+int(m[2])/60
        else:
            m=re.search(r'\b(morning|evening|afternoon) at (\d{1,2})\b',q)
            if m: h=care.hour(m[2]+(' am' if m[1]=='morning' else ' pm'))
    if h is None:return None
    arrival=dt.datetime.combine(date,dt.time(),now.tzinfo)+dt.timedelta(minutes=round(h*60))
    return int(arrival.timestamp()) if arrival>now else None


def quantity(q,field):
    import language
    q=re.sub(r'\s+please$','',q.strip())
    if field=='age':
        q=q.replace('years-old','years old').replace('year-old','year old')
        q=re.sub(r"^(?:(?:i am|i'm|im|he is|she is|the patient is|patient is)|(?:my |his |her |the patient's |patient's )?age(?: is)?)\s+",'',q)
        q=re.sub(r'(?:\s+|-)(?:years?|yrs?)(?: old)?$','',q)
        if re.search(r'[-−]\s*\d|\d[.]\d',q):return None
        nums=re.findall(r'\b(\d{1,3})\b',q)
        if nums and len(set(nums))==1:
            return int(nums[0])
    else:
        q=re.sub(r'^(?:(?:i|we) (?:(?:will|would like to) )?(?:need|want|stay)(?: (?:it|a bed|the bed))?(?: for)?|(?:a |my )?stay(?: is)?(?: for| of)?|for)\s+','',q)
        q=re.sub(r'\s+(?:days?|nights?)$','',q)
    return language.number(q)

def turn(sid,question,previous,lang='en',*,readonly=False,public=False,draft_loaded=False,draft_row=None,slots=None):
    import language
    if draft_loaded:
        row=draft_row
    else:
        with care.connect(readonly=True) as c:
            row=c.select('booking_calls', ['state'], where={'session': {'$eq': sid}}).fetchone()
    state=json.loads(row[0]) if row else {}
    step=state.get('step','')
    normalized=language.normalize(question,'') if lang!='en' else question
    clean=' '.join(normalized.lower().translate(str.maketrans('','',',!?')).split())
    clean=re.sub(r'(?<!\d)\.|\.(?!\d)','',clean)
    clean=re.sub(r'^(?:okay |ok |wait |please |forget that |forget it |and |actually (?=forget |book |i want|can i))+(?=.+)','',clean)
    if not step and clean in ('hello','hi','hey','namaste'):
        return language.translate(care.answer('hello',readonly=True,public=readonly or public),lang)
    if not step and re.match(r'^(how many|how much|what|which|when|where|is there|are there|do you have) ',clean):
        return language.translate(care.answer(clean,previous,readonly=True,public=readonly or public),lang)
    if clean in ('can i book','i want to book','book','can i make a booking') and not step:
        return result('Yes. Would you like a bed, a doctor appointment, a lab test or a scheduled ambulance?' if lang=='en' else 'बेड, डॉक्टर, जाँच या एम्बुलेंस में से क्या बुक करना है?')
    info=None
    # Resolve lookups before taking a write lock, including local model fallback.
    lookup=(conversation.INFO.search(clean) or clean in ('hello','hi','who are you','what about tomorrow')
            or (state.get('paused') and re.match(r'^(what about |and |tomorrow$|today$)',clean) and step not in ('time','arrival')))
    if step and not lookup and not conversation.target(clean) and re.search(r'^(is |does |do |could |would |i wonder |tell |have |may i |can i |can we |how |why |anywhere )',clean):
        lookup=True
    if clean in ('what','what was that') or re.search(r'\b(change|correct|make it|i meant)\b',clean):lookup=False
    if step and lookup and not conversation.target(clean) and clean not in ('next available','next available slot','can i book','can i reserve','may i book'):
        if re.search('cost|fee|price|how much',clean) and not re.search('bed|doctor|test|lab|ambulance',clean):
            if state.get('kind'):clean+=' '+state['kind'].lower()+' bed'
            elif state.get('fee'):info=result(f"The charge is {state['fee']} rupees.")
        if not info:
            info=care.answer(clean,previous,readonly=True,public=readonly or public)
            if info['topic']=='' and info['reply'].startswith('I could not'):
                info['reply']='I can help with hospital information and bookings. Could you rephrase that?'
    if conversation.target(clean)=='Ambulance':
        clean=re.sub(r'non[ -]?emergency|not an emergency','scheduled',clean)
    if lang!='en' and step in ('name','pickup','destination') and not info and not conversation.target(clean) and clean not in conversation.RESUME+conversation.PAUSE+('cancel','stop','yes','resume','continue'):
        clean=language.normalize(question,step)
    elif lang!='en' and step in ('age','mobile','otp') and not info:
        clean=language.normalize(question,step)
    # Deterministic extraction sees the untouched transcript (especially email
    # punctuation); NLU slots can add fields but must not erase explicit ones.
    if not isinstance(slots,dict):slots={}
    detected=_extract_bed_slots(question)
    detected.update({k:v for k,v in slots.items() if v not in (None,'')})
    r=process_turn(sid,clean,previous,lang,info,readonly=readonly or public,public=public,slots=detected,raw_question=question)
    if r.pop('localized',False):
        r['detour']=True
        return r
    return language.translate(r,lang)

class _NeedsReservationGuard(Exception):
    pass


class _DraftOnly:
    # Never allow a speculative turn to change inventory without the shared guard.
    is_mongo=True
    def __init__(self,c):
        self.select=c.select
        self.has_table=c.has_table
        self._c=c

    def insert(self,table,*args,**kwargs):
        if table!='booking_calls':raise _NeedsReservationGuard
        return self._c.insert(table,*args,**kwargs)

    def delete(self,table,*args,**kwargs):
        if table!='booking_calls':raise _NeedsReservationGuard
        return self._c.delete(table,*args,**kwargs)

    def update(self,table,*args,**kwargs):
        if table!='booking_calls':raise _NeedsReservationGuard
        return self._c.update(table,*args,**kwargs)


def process_turn(sid,question,previous,lang='en',info=None,*,readonly=False,public=False,slots=None,raw_question=None):
    q=' '.join(question.lower().translate(str.maketrans('','',',!?')).split()).replace('i c u','icu')
    q=re.sub(r'(?<!\d)\.|\.(?!\d)','',q)
    words='zero one two three four five six seven eight nine ten eleven twelve'.split()
    q=re.sub(r'\b('+'|'.join(words)+r')\b',lambda m:str(words.index(m[0])),q)
    try:approved=delivery.approval(sid,q)
    except RuntimeError:
        return result('Twilio could not check the code. Try again shortly.',step='otp',localized=True)
    normalized=q
    def mutate(c):
        q=normalized
        row=c.select('booking_calls', ['state', 'expires'], where={'session': {'$eq': sid}}).fetchone()
        if isinstance(c,_DraftOnly) and row and (row[1]<=stamp() or json.loads(row[0]).get('step') not in ('type','arrival','doctor','time','name','age')):
            raise _NeedsReservationGuard
        if row and row[1]<=stamp():
            expire(c)
            return result('Your session expired. Please start a new booking.')
        # Skip hospital-wide waitlist/expiry sweeps on steps that do not allocate slots.
        step_now=json.loads(row[0]).get('step') if row else None
        if not isinstance(c,_DraftOnly) and (not c.is_mongo or (row and step_now not in ('type','arrival','name','age','mobile','otp'))):
            expire(c, include_waitlist=(step_now not in ('days','confirm')))
        d=json.loads(row[0]) if row else None
        if d and d['step']=='otp' and q in ('resend','resend otp','resend code','फिर से भेजें'):
            code=delivery.issue(c,sid,d)
            if code:
                c.update('booking_calls', {'state': json.dumps(d)}, {'session': {'$eq': sid}})
            return result('Please wait before requesting another code.',otp=code,step='otp',
                          service=d.get('service','Bed'),holdUntil=d.get('expires'),limited=not code)
        if d:
            decision=conversation.control(c,sid,d,q,lang,info)
            if isinstance(decision,dict):return decision
            d,q=decision
        if not d and conversation.target(q) and re.search(r'\b(get|make|arrange|schedule)\b',q) and not re.search(r'\b(cancel|reschedule|book)\b',q):
            q='book '+q
        if public and not d and re.search(r'\b(cancel|reschedule|move|postpone)\b',q):
            return result('Please contact reception to change an existing reservation.')
        if not d or 'service' in d:
            reply=services.route(c,sid,d,q,approved,raw_text=raw_question or question)
            if reply:return reply
        if d or (re.search(r'\b(book|reserve|need|want|booking)\b',q) and re.search(r'\b(bed|room)\b',q) and not re.search(r"\b(cancel|not|never|don't|dont)\b",q)):
            if not sid: return result('Start a voice call to book a bed.')
            return advance(c,sid,d or {'step':'type'},q,approved,slots=slots)
    def draft_only(c):
        if not c.is_mongo:raise _NeedsReservationGuard
        return mutate(_DraftOnly(c))
    if care.storage.backend()=='mongodb':
        try:
            r=care.transact(draft_only,guards=[])
        except _NeedsReservationGuard:
            r=care.transact(mutate,timeout=15,max_attempts=15)
    else:
        r=care.transact(mutate)
    if r is not None:return r
    return care.answer(question,previous,readonly=readonly or public,public=readonly or public)

def _extract_bed_slots(q, hinted=None):
    """Extract multiple bed-booking fields from a single natural utterance."""
    out={}
    hinted=hinted if isinstance(hinted,dict) else {}
    kind=next((k for k in KINDS if re.search(r'\b'+k.lower()+r'\b',q)),None)
    if not kind and isinstance(hinted.get('kind'),str):
        hk=hinted['kind'].strip().lower()
        kind=next((k for k in KINDS if k.lower()==hk),None)
    if kind:
        out['kind']=kind
    # Arrival time/date (supports "for tomorrow at 10 am", "right now", "starting today 5 pm")
    arr=parse_arrival(q)
    if arr is None and re.search(r'\b(now|immediately|right now|as soon as possible)\b',q):
        arr=stamp()
    if arr is None and re.search(r'\btoday\b',q) and not re.search(r'\b(?:at\s+\d|\d{1,2}:\d{2})\b',q):
        arr=stamp()
    if arr is None and isinstance(hinted.get('arrival'),str) and hinted['arrival'].strip():
        arr=parse_arrival(hinted['arrival'].strip().lower())
    if arr is not None:
        out['arrival']=arr
    # Number of days ("for 3 days", "2 nights", "one day", "a couple of nights", "a day")
    _dwords={'a':1,'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,'ten':10}
    dm=re.search(r'\b(?:for\s+)?(\d{1,2})\s+(?:days?|nights?)\b',q)
    if dm and 1<=int(dm[1])<=30:
        out['days']=int(dm[1])
    elif 'couple of nights' in q or 'couple of days' in q:
        out['days']=2
    else:
        wm=re.search(r'\b(?:for\s+)?(a|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:days?|nights?)\b',q)
        if wm:
            out['days']=_dwords[wm[1]]
        elif isinstance(hinted.get('days'),(int,float)) and 1<=int(hinted['days'])<=30:
            out['days']=int(hinted['days'])
    # Age ("age 32", "my age is 15", "32 years old", "25 yrs", "15 years")
    am=re.search(r'\b(?:(?:my |his |her |patient(?:\'s|s)? )?age(?: is)?\s*(\d{1,3})|(\d{1,3})\s*(?:years?|yrs?)(?:\s*old)?)\b',q)
    if am:
        val=int(am[1] or am[2])
        if 0<=val<=120:
            out['age']=val
    elif isinstance(hinted.get('age'),(int,float)) and 0<=int(hinted['age'])<=120:
        out['age']=int(hinted['age'])
    # Patient name ("my name is Udit", "this is Udit", "name is Rahul Kumar", "patient full name is Udit")
    nm=re.search(r"\b(?:my name is|this is|i am|patient(?:'s|s)? (?:full )?name is|name(?: is)?|for patient)\s+([a-z\u0900-\u097f][a-z\u0900-\u097f '-]{1,40})",q)
    if nm:
        cand=re.split(r"\b(?:i|i'm|im|we|my|his|her|age|and|for|from|here|want|need|book|booking|general|private|icu|emergency|tomorrow|today|starting|mobile|number|phone|contact|\d)\b",nm[1],1)[0].strip()
        if 2<=len(cand)<=50 and cand.lower() not in ('here','looking','trying','calling','booking','a','the','calling'):
            out['name']=cand.title()
    elif isinstance(hinted.get('name'),str) and 2<=len(hinted['name'].strip())<=50:
        out['name']=hinted['name'].strip().title()
    # 10-digit Indian mobile number (even spaced out in voice transcripts)
    mm=re.search(r'(?:91[\s-]*)?([6-9](?:[\s-]*\d){9})\b',q)
    if mm:
        digits=re.sub(r'\D','',mm[1])
        if re.fullmatch(r'[6-9]\d{9}',digits):
            out['mobile']=digits
    # Compact caller answers commonly start with "Udit age 22 ...".
    if 'name' not in out:
        compact=re.match(r"\s*([a-z\u0900-\u097f][a-z\u0900-\u097f '-]{1,48}?)\s+(?=(?:age|aged|mobile|phone|email|number)\b)",q,re.I)
        if compact:
            name=compact.group(1).strip(" '-")
            if name.lower() not in ('my','patient','the patient'):
                out['name']=name.title()
    try:
        import payment_email
        marker=re.search(r"\b(?:my\s+)?e-?mail(?:\s+address)?(?:\s+is)?\s+(.+)$",q,re.I)
        email=payment_email.address(marker.group(1) if marker else q)
    except Exception:
        email=None
    if email:
        out['email']=email
    elif isinstance(hinted.get('email'),str):
        try:
            import payment_email
            email=payment_email.address(hinted['email'])
        except Exception:
            email=None
        if email:out['email']=email
    return out


_MISSING_LABELS = (
    ('kind', 'bed type'),
    ('arrival', 'arrival date and time'),
    ('days', 'number of days'),
    ('name', "patient's full name"),
    ('age', 'age'),
    ('mobile', '10-digit mobile number'),
)


def _missing_fields(d):
    return [(k, label) for k, label in _MISSING_LABELS if d.get(k) is None]


def _grouped_prompt(d):
    missing = _missing_fields(d)
    if not missing:
        return ''
    if len(missing) == 1:
        return prompt(d)
    labels = [label for _, label in missing]
    if len(labels) == 2:
        joined = f'{labels[0]} and {labels[1]}'
    else:
        joined = ', '.join(labels[:-1]) + ', and ' + labels[-1]
    return f'Please share the {joined}.'


def _available_summary(c, *, exclude=None, start=None, end=None):
    """Return (available_types, full_types) across KINDS WITHOUT exposing exact counts."""
    t=stamp()
    if start is not None and end is not None:
        blocked={row[0] for row in c.select('bookings',['bed'],{
            'status':{'$in':ACTIVE_STATES},'arrival':{'$lt':end},'departure':{'$gt':start}})}
    else:
        blocked={row[0] for row in c.select('bookings',['bed'],{
            'status':{'$in':ACTIVE_STATES},'arrival':{'$lte':t},'departure':{'$gt':t},
            '$or':[{'status':{'$ne':'On Hold'}},{'expires':{'$gt':t}}]})}
    counts={k:0 for k in KINDS}
    for key,typ,status in c.select('beds',['id','type','status'],order=[('id',1)]):
        if typ in counts and status=='Vacant' and key not in blocked:
            counts[typ]+=1
    avail=[k for k in KINDS if k!=exclude and counts[k]>0]
    full=[k for k in KINDS if k!=exclude and counts[k]==0]
    return avail,full


def advance(c,sid,d,q,approved=None,*,slots=None):
    def ask(prefix='',grouped=False,**extra):
        body=_grouped_prompt(d) if grouped else prompt(d)
        text=conversation.remember(d,prefix+body)
        c.insert('booking_calls', {'session': sid, 'state': json.dumps(d), 'expires': d.get('expires',stamp()+TTL)}, replace=True)
        return result(text,step=d['step'],holdUntil=d.get('expires'),**extra)
    step=d['step']
    if re.fullmatch(r'(please )?(cancel|stop|never mind|nevermind|no|no thanks)( (my |the |this )?(reservation|booking|it|please))?',q):
        cancel(c,sid)
        return result('Booking cancelled. No bed is held.')
    extracted=_extract_bed_slots(q,slots)
    kind=extracted.get('kind')
    # Handle natural ANY-format multi-slot requests in 1 hop — extract everything
    # given and ask for ALL remaining missing details in a single grouped question!
    if step in ('type','arrival','days','name','age','mobile') and not (kind and 'id' in d and re.search('switch|change|instead',q)):
        if extracted or step=='type':
            notes=[]
            if not d.get('kind') and extracted.get('kind'):
                d['kind']=extracted['kind']
                rate_row=c.select('beds',['daily'],where={'type':{'$eq':d['kind']}}).fetchone()
                if not rate_row:
                    d.pop('kind',None)
                else:
                    rate=rate_row[0]
                    available=any(r[4]=='Vacant' for r in beds(c,d['kind']))
                    if available:
                        notes.append(f"{d['kind']} is {rate} rupees per day.")
                    else:
                        avail,_=_available_summary(c,exclude=d['kind'])
                        alt=f" Only {', '.join(avail)} available right now." if avail else ' No other bed types are free right now.'
                        notes.append(f"All {d['kind']} beds are full right now.{alt}")
            if not d.get('arrival') and extracted.get('arrival'):
                d['arrival']=extracted['arrival']
                d.pop('arrival_date',None)
                notes.append(f"Arrival {display(d['arrival'])}.")
            if not d.get('days') and extracted.get('days'):
                d['days']=extracted['days']
                notes.append(f"For {d['days']} day{'s' if d['days']!=1 else ''}.")
            if d.get('kind') and d.get('arrival') and d.get('days') and not d.get('id'):
                if not allocate(c,sid,d):
                    full_kind=d['kind']
                    days_val=d['days']
                    d.pop('kind',None);d.pop('days',None)
                    avail,_=_available_summary(c,exclude=full_kind,start=d['arrival'],end=d['arrival']+days_val*86400)
                    alt=f" Only {', '.join(avail)} available for those dates." if avail else ' No other bed types are available for those dates.'
                    d['step']='type'
                    return ask(f'All {full_kind} beds are full for that period.{alt} ',grouped=True)
                notes.append(f"Bed {d['bed']} held ({d['total']} rupees).")
            if not d.get('name') and extracted.get('name'):
                d['name']=extracted['name']
            if d.get('age') is None and extracted.get('age') is not None:
                d['age']=extracted['age']
            if not d.get('mobile') and extracted.get('mobile'):
                d['mobile']=extracted['mobile']
            if not d.get('email') and extracted.get('email'):
                d['email']=extracted['email']
            # Show bed availability (no counts) when kind is still missing
            if not d.get('kind'):
                avail,full=_available_summary(c)
                if not avail:
                    notes.append('All beds are full right now.')
                elif full:
                    notes.append(f"{', '.join(full)} full; only {', '.join(avail)} available.")
                else:
                    notes.append(f"{', '.join(avail)} beds are available.")
            # If any required detail is missing, ask for ALL missing ones in 1 hop!
            for field,target in (('kind','type'),('arrival','arrival'),('days','days'),('name','name'),('age','age'),('mobile','mobile')):
                if d.get(field) is None:
                    d['step']=target
                    return ask((' '.join(notes)+' ') if notes else '',grouped=True)
            if d.get('mobile'):
                code=delivery.issue(c,sid,d)
                if not code:
                    d['step']='mobile'
                    return ask((' '.join(notes)+' ') if notes else '',limited=True)
                d['step']='otp'
                return ask((' '.join(notes)+' ') if notes else '',otp=code)
            d['step']='mobile'
            return ask((' '.join(notes)+' ') if notes else '')
    if step=='type' or (kind and re.search('switch|change|instead|bed|room',q)):
        if not kind:
            avail,full=_available_summary(c)
            if not avail:
                return ask('All beds are full right now. For a future stay, choose a type. ')
            if full:
                return ask(f"{', '.join(full)} beds are full right now. Only {', '.join(avail)} available. ")
            return ask(f"{', '.join(avail)} beds are available. ")
        if 'id' in d:
            changed=dict(d,kind=kind)
            if not allocate(c,sid,changed):
                avail,_=_available_summary(c,exclude=kind,start=d['arrival'],end=d['arrival']+d['days']*86400)
                alt=f" Only {', '.join(avail)} available for your stay." if avail else ' No other bed types are available for those dates.'
                return ask(f'{kind} beds are full for your dates.{alt} Your original hold remains. ')
            d.update(changed)
            return ask(f"Switched to {kind} for {d['total']} rupees. ")
        d.update(kind=kind,step='arrival')
        rate_row=c.select('beds', ['daily'], where={'type': {'$eq': kind}}).fetchone()
        if not rate_row:
            d['step']='type'
            return ask(f'No {kind} beds are listed. ')
        rate=rate_row[0]
        available=any(r[4]=='Vacant' for r in beds(c,kind))
        if available:
            availability='Available now.'
        else:
            avail,_=_available_summary(c,exclude=kind)
            alt=f" Only {', '.join(avail)} available right now." if avail else ' No other beds are free right now.'
            availability=f'All {kind} beds are full right now.{alt} You can still check a future date or switch type.'
        return ask(f'{kind} costs {rate} rupees per day. {availability} ')
    if step=='arrival':
        start=parse_arrival(q,d.get('arrival_date'))
        if start is None:
            day=arrival_date(q)
            if day and day>=care.now().date():
                d['arrival_date']=str(day)
                return ask()
            return ask('Please give a valid future time in India. ')
        d.pop('arrival_date',None)
        d.update(arrival=start,step='days')
    elif step=='days':
        n=quantity(q,'days')
        if n is None or not 1<=n<=30:return ask()
        d['days']=n
        if not allocate(c,sid,d):
            d['step']='type'
            avail,_=_available_summary(c,exclude=d['kind'],start=d['arrival'],end=d['arrival']+n*86400)
            reason='The beds free now have overlapping reservations or holds.' if any(r[4]=='Vacant' for r in beds(c,d['kind'])) else 'No bed is free for the entire stay.'
            alt=f" Only these are available for your dates: {', '.join(avail)}." if avail else ' No other bed types are available for those dates.'
            return ask(f"All {d['kind']} beds are full for that period. {reason}{alt} Try another type or say cancel. ")
        d['step']='name'
        return ask(f"Bed {d['bed']} is on hold for ten minutes. ")
    elif step=='name':
        name=re.sub(r"^(?:(?:(?:a|the) )?(?:patient(?:'s|s)? |my |his |her )?(?:full )?name is|the name is|i am|it's) ",'',q)
        if not re.fullmatch(r"[a-zऀ-ॿಅ-ೣ][a-zऀ-ॿಅ-ೣ '-]{1,59}",name) or name in ('yes','confirm','okay'):return ask()
        d.update(name=name.title(),step='age')
    elif step=='age':
        n=quantity(q,'age')
        if n is None or not 0<=n<=120:return ask('Please provide an age from zero to 120. ')
        d['age']=n
        if d.get('mobile'):
            # Mobile was already given in a one-shot sentence — issue OTP immediately!
            code=delivery.issue(c,sid,d)
            if not code:
                d['step']='mobile'
                return ask(limited=True)
            d['step']='otp'
            return ask(otp=code)
        d['step']='mobile'
    elif step=='mobile':
        mobile=re.sub(r'\D','',q)
        if not re.fullmatch(r'(?:91)?[6-9]\d{9}',mobile):return ask('Invalid number. ')
        d.update(mobile=mobile[-10:])
        code=delivery.issue(c,sid,d)
        if not code:return ask(limited=True)
        d['step']='otp'
        return ask(otp=code)
    elif step=='otp':
        accepted=delivery.check(c,sid,d,q,approved)
        if accepted is None:
            d['step']='mobile'
            d.pop('code',None)
            return ask()
        if not accepted:return ask('Invalid code. ')
        d.pop('code')
        d['step']='confirm'
        return ask(verified=True)
    elif step=='confirm':
        if q not in ('yes','confirm','confirm it','yes confirm','yes confirm it','yes please','i confirm','confirm booking','yes book it'):return ask()
        if delivery.real(c,sid) and not delivery.verified(c,sid,d['mobile']):
            d['step']='mobile'
            return ask()
        status='Pending approval' if d['kind'] in ('ICU','Emergency') else 'Reserved'
        ok=c.update('bookings', {'patient': d['name'], 'age': d['age'], 'mobile': d['mobile'], 'status': status, 'expires': None}, {'$and': [{'$and': [{'$and': [{'id': {'$eq': d['id']}}, {'session': {'$eq': sid}}]}, {'status': {'$eq': 'On Hold'}}]}, {'expires': {'$gt': stamp()}}]}).rowcount
        c.delete('booking_calls', {'session': {'$eq': sid}})
        if not ok:return result('Your hold expired. Please start again.')
        if delivery.real(c,sid):
            c.insert('sms_bookings', {'reference': d['id']}, ignore=True)
        return result(f"{d['id']}. Bed {d['bed']} "+('reserved.' if status=='Reserved' else 'requested. Waiting for staff approval.'),booking=d['id'],_notifyEmail=d.get('email'))
    return ask()
