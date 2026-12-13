"""Local demo reservations. All allocations and transitions take a SQLite write lock."""
import datetime as dt
import json
import re
import delivery
import care, services, conversation

TTL = 600
KINDS = ('General','Private','ICU','Emergency')
ACTIVE = "('On Hold','Reserved','Pending approval','Admitted')"

def setup():
    with care.connect() as c:
        services.setup(c)
        delivery.setup(c)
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

def expire(c):
    t=stamp()
    c.execute("UPDATE bookings SET status='Expired' WHERE (status='On Hold' AND expires<=?) OR (status IN ('Reserved','Pending approval') AND departure<=?)",(t,t))
    c.execute('DELETE FROM booking_calls WHERE expires<=?',(t,))

def beds(c,kind=None,at=None):
    t=stamp() if at is None else at
    return c.execute(f"""SELECT b.id,b.type,b.room,b.daily,
        CASE WHEN b.status!='Vacant' THEN b.status ELSE coalesce(
        (SELECT status FROM bookings WHERE bed=b.id AND status IN {ACTIVE}
        AND arrival<=? AND departure>? AND (status!='On Hold' OR expires>?)), 'Vacant') END
        FROM beds b WHERE ? IS NULL OR b.type=? ORDER BY b.id""",(t,t,stamp(),kind,kind)).fetchall()

def overview(c,kind=None):
    """Show the first active or upcoming commitment separately from physical use."""
    t=stamp()
    upcoming={}
    for bed,status,start,end in c.execute("""
        SELECT bed,status,arrival,departure FROM bookings
        WHERE status IN ('Reserved','Pending approval','On Hold') AND departure>?
        AND (status!='On Hold' OR expires>?) ORDER BY arrival,id""",(t,t)):
        upcoming.setdefault(bed,(status,display(start),display(end)))
    for key,typ,room,rate,physical in c.execute(
            'SELECT * FROM beds WHERE ? IS NULL OR type=? ORDER BY id',(kind,kind)):
        state,start,end=upcoming.get(key,(physical,'—','—'))
        yield (key,typ,room,rate,state if physical=='Vacant' else physical,physical,start,end)

def schedule(c):
    """Each commitment has its own row, even for repeat stays in one bed."""
    rows=c.execute("""SELECT r.id, r.bed, b.type, b.room, r.patient, r.status,
        r.arrival, r.departure, r.expires FROM bookings r JOIN beds b ON b.id=r.bed
        WHERE r.status IN ('Reserved','Pending approval','On Hold','Admitted')
        AND (r.departure>? OR r.status='Admitted')
        AND (r.status!='On Hold' OR r.expires>?) ORDER BY r.arrival,r.id""",(stamp(),stamp()))
    names=[col[0] for col in rows.description]
    return [dict(zip(names,row)) for row in rows]

def records(c):
    data=care.records(c)
    services.records(c,data)
    data['beds']=[data['beds'][0]+['physical','arrival','departure'],*overview(c)]
    history=[['ID','bed','status','patient','mobile','arrival','days','estimate (₹)','age','departure','hold until','payment']]
    for key,bed,status,name,mobile,start,n,total,age,end,expiry in c.execute(
        'SELECT id,bed,status,patient,mobile,arrival,days,total,age,departure,expires FROM bookings ORDER BY rowid DESC'):
        history.append([key,bed,status,name,'••••••'+mobile[-4:] if mobile else '—',display(start),n,total,age,display(end),
                        display(expiry) if status=='On Hold' else '—','At reception' if status in ('Reserved','Admitted','Discharged') else '—'])
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_payments'").fetchone():
        payments=c.execute("SELECT reference,amount,state FROM desk_payments ORDER BY rowid DESC").fetchall()
        data['payments']=[['Booking','Test deposit (₹)','Status'],*payments]
        states={ref:state for ref,_,state in payments}
        for row in history[1:]:
            if row[0] in states:row[-1]=states[row[0]]
    data['bookings']=history
    return data

def allocate(c,sid,d):
    start=d['arrival']
    end=start+d['days']*86400
    row=c.execute(f"""SELECT id,daily FROM beds WHERE type=? AND status='Vacant'
        AND NOT EXISTS(SELECT 1 FROM bookings WHERE bed=beds.id AND status IN {ACTIVE}
        AND arrival<? AND departure>? AND id!=?) ORDER BY id LIMIT 1""",
        (d['kind'],end,start,d.get('id',''))).fetchone()
    if not row:
        return False
    bed,rate=row
    d.update(bed=bed,total=rate*d['days'],rate=rate)
    if 'id' in d:
        c.execute('UPDATE bookings SET bed=?,arrival=?,departure=?,days=?,total=? WHERE id=?',
                  (bed,start,end,d['days'],d['total'],d['id']))
    else:
        key='VAN-'+str(1001+c.execute('SELECT count(*) FROM bookings').fetchone()[0])
        d.update(id=key,expires=stamp()+TTL)
        c.execute("""INSERT INTO bookings(id,bed,arrival,departure,days,total,status,expires,session)
                  VALUES(?,?,?,?,?,?,'On Hold',?,?)""",(key,bed,start,end,d['days'],d['total'],d['expires'],sid))
    return True

def staff(action,key,time=None):
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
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
            ok=c.execute("UPDATE beds SET status='Vacant' WHERE id=? AND status='Cleaning'",(key,)).rowcount
            return 'Bed available.' if ok else 'Bed is not being cleaned.'
        if action=='Discharge':
            if not c.execute("UPDATE beds SET status='Cleaning' WHERE id=? AND status='Occupied'",(key,)).rowcount:
                return 'Bed is not occupied.'
            c.execute("UPDATE bookings SET status='Discharged' WHERE bed=? AND status='Admitted'",(key,))
            c.execute('UPDATE patients SET bed=NULL WHERE bed=?',(key,))
            return 'Discharged. Mark the bed cleaned when ready.'
        row=c.execute('SELECT status,bed,patient,age,arrival,session FROM bookings WHERE id=?',(key,)).fetchone()
        if not row: return 'Reservation not found.'
        status,bed,name,age,start,sid=row
        if action=='Cancel' and status in ('On Hold','Reserved','Pending approval'):
            if status=='On Hold': c.execute('DELETE FROM booking_calls WHERE session=?',(sid,))
            new='Cancelled'
        elif action=='Approve' and status=='Pending approval':
            new='Reserved'
        elif action=='Admit' and status=='Reserved':
            if start>stamp(): return 'Wait until the scheduled arrival.'
            if not c.execute("UPDATE beds SET status='Occupied' WHERE id=? AND status='Vacant'",(bed,)).rowcount:
                return 'Bed unavailable. Check cleaning and occupancy.'
            c.execute('INSERT INTO patients(id,name,age,bed) VALUES(?,?,?,?)',('P-'+key,name,age,bed))
            new='Admitted'
        else: return 'That action is no longer available.'
        c.execute('UPDATE bookings SET status=? WHERE id=?',(new,key))
        return f'{key} · {new}'

def result(text,**extra):
    return dict(reply=text,topic='beds',source='CarePlus',**extra)

def cancel(c,sid):
    c.execute("UPDATE bookings SET status='Cancelled' WHERE session=? AND status='On Hold'",(sid,))
    c.execute('DELETE FROM booking_calls WHERE session=?',(sid,))

def end(sid):
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        cancel(c,sid)

def prompt(d):
    step=d['step']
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

def parse_arrival(q):
    now=care.now()
    if q in ('now','right now','immediately','today now','as soon as possible'): return stamp()
    date=care.date_for(q)
    match=re.search(r'\d{4}-\d\d-\d\d',q)
    if match:
        try: date=dt.date.fromisoformat(match[0])
        except ValueError: return None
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

def turn(sid,question,previous,lang='en'):
    import language
    with care.connect() as c:
        row=c.execute('SELECT state FROM booking_calls WHERE session=?',(sid,)).fetchone()
    state=json.loads(row[0]) if row else {}
    step=state.get('step','')
    normalized=language.normalize(question,'') if lang!='en' else question
    clean=' '.join(normalized.lower().translate(str.maketrans('','','.,!?')).split())
    clean=re.sub(r'^(?:okay |ok |wait |please |forget that |forget it |and |actually (?=forget |book |i want|can i))+(?=.+)','',clean)
    if not step and re.match(r'^(how many|how much|what|which|when|where|is there|are there|do you have) ',clean):
        return language.translate(care.answer(clean,previous,readonly=True),lang)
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
            info=care.answer(clean,previous,readonly=True)
            if info['topic']=='' and info['reply'].startswith('I could not'):
                info['reply']='I can help with hospital information and bookings. Could you rephrase that?'
    if conversation.target(clean)=='Ambulance':
        clean=re.sub(r'non[ -]?emergency|not an emergency','scheduled',clean)
    if lang!='en' and step in ('name','pickup','destination') and not info and not conversation.target(clean) and clean not in conversation.RESUME+conversation.PAUSE+('cancel','stop','yes','resume','continue'):
        clean=language.normalize(question,step)
    elif lang!='en' and step in ('age','mobile','otp') and not info:
        clean=language.normalize(question,step)
    r=process_turn(sid,clean,previous,lang,info)
    if r.pop('localized',False):
        r['detour']=True
        return r
    return language.translate(r,lang)

def process_turn(sid,question,previous,lang='en',info=None):
    q=' '.join(question.lower().translate(str.maketrans('','','.,!?')).split()).replace('i c u','icu')
    words='zero one two three four five six seven eight nine ten eleven twelve'.split()
    q=re.sub(r'\b('+'|'.join(words)+r')\b',lambda m:str(words.index(m[0])),q)
    try:approved=delivery.approval(sid,q)
    except RuntimeError:
        return result('Twilio could not check the code. Try again shortly.',step='otp',localized=True)
    with care.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT state,expires FROM booking_calls WHERE session=?',(sid,)).fetchone()
        expire(c)
        if row and row[1]<=stamp(): return result('Your session expired. Please start a new booking.')
        d=json.loads(row[0]) if row else None
        if d and d['step']=='otp' and q in ('resend','resend otp','resend code','फिर से भेजें'):
            code=delivery.issue(c,sid,d)
            if code:
                c.execute('UPDATE booking_calls SET state=? WHERE session=?',(json.dumps(d),sid))
            return result('Please wait before requesting another code.',otp=code,step='otp',
                          service=d.get('service','Bed'),holdUntil=d.get('expires'),limited=not code)
        if d:
            decision=conversation.control(c,sid,d,q,lang,info)
            if isinstance(decision,dict):return decision
            d,q=decision
        if not d and conversation.target(q) and re.search(r'\b(get|make|arrange|schedule)\b',q) and not re.search(r'\b(cancel|reschedule|book)\b',q):
            q='book '+q
        if not d or 'service' in d:
            reply=services.route(c,sid,d,q,approved)
            if reply:return reply
        if d or (re.search(r'\b(book|reserve|need|want|booking)\b',q) and re.search(r'\b(bed|room)\b',q) and not re.search(r"\b(cancel|not|never|don't|dont)\b",q)):
            if not sid: return result('Start a voice call to book a bed.')
            return advance(c,sid,d or {'step':'type'},q,approved)
    return care.answer(question,previous)

def advance(c,sid,d,q,approved=None):
    def ask(prefix='',**extra):
        text=conversation.remember(d,prefix+prompt(d))
        c.execute('INSERT OR REPLACE INTO booking_calls VALUES(?,?,?)',(sid,json.dumps(d),d.get('expires',stamp()+TTL)))
        return result(text,step=d['step'],holdUntil=d.get('expires'),**extra)
    step=d['step']
    if re.fullmatch(r'(please )?(cancel|stop|never mind|nevermind|no|no thanks)( (my |the |this )?(reservation|booking|it|please))?',q):
        cancel(c,sid)
        return result('Booking cancelled. No bed is held.')
    kind=next((k for k in KINDS if re.search(r'\b'+k.lower()+r'\b',q)),None)
    if step=='type' or (kind and re.search('switch|change|instead|bed|room',q)):
        if not kind:
            if not any(r[4]=='Vacant' for r in beds(c)):
                return ask('All beds are full right now. For a future stay, choose a type. ')
            return ask()
        if 'id' in d:
            changed=dict(d,kind=kind)
            if not allocate(c,sid,changed): return ask('That type is unavailable. Your original hold remains. ')
            d.update(changed)
            return ask(f"Switched to {kind} for {d['total']} rupees. ")
        d.update(kind=kind,step='arrival')
        rate=c.execute('SELECT daily FROM beds WHERE type=?',(kind,)).fetchone()[0]
        available=sum(r[4]=='Vacant' for r in beds(c,kind))
        availability=f'{available} available now. I’ll check your full stay once I have the dates.' if available else f'All {kind} beds are full right now. You can check a future date.'
        return ask(f'{kind} costs {rate} rupees per day. {availability} ')
    if step=='arrival':
        start=parse_arrival(q)
        if start is None:return ask('Please give a valid future time in India. ')
        d.update(arrival=start,step='days')
    elif step=='days':
        m=re.fullmatch(r'(?:for )?(\d{1,2})(?: days?| nights?)?',q)
        if not m or not 1<=int(m[1])<=30:return ask()
        d['days']=int(m[1])
        if not allocate(c,sid,d):
            d['step']='type'
            reason='The beds free now have overlapping reservations or holds.' if any(r[4]=='Vacant' for r in beds(c,d['kind'])) else 'No bed is free for the entire stay.'
            return ask(f"All {d['kind']} beds are full for that period. {reason} Try another type or say cancel. ")
        d['step']='name'
        return ask(f"Bed {d['bed']} is on hold for ten minutes. ")
    elif step=='name':
        name=re.sub(r"^(?:(?:(?:a|the) )?(?:patient(?:'s|s)? |my |his |her )?(?:full )?name is|the name is|i am|it's) ",'',q)
        if not re.fullmatch(r"[a-zऀ-ॿ][a-zऀ-ॿ '-]{1,59}",name) or name in ('yes','confirm','okay'):return ask()
        d.update(name=name.title(),step='age')
    elif step=='age':
        m=re.fullmatch(r'(?:i am |age )?(\d{1,3})(?: years? old)?',q)
        if not m or int(m[1])>120:return ask('Please provide an age from zero to 120. ')
        d.update(age=int(m[1]),step='mobile')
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
        ok=c.execute("""UPDATE bookings SET patient=?,age=?,mobile=?,status=?,expires=NULL
            WHERE id=? AND session=? AND status='On Hold' AND expires>?""",
            (d['name'],d['age'],d['mobile'],status,d['id'],sid,stamp())).rowcount
        c.execute('DELETE FROM booking_calls WHERE session=?',(sid,))
        if not ok:return result('Your hold expired. Please start again.')
        if delivery.real(c,sid):
            c.execute('INSERT OR IGNORE INTO sms_bookings VALUES(?)',(d['id'],))
        return result(f"{d['id']}. Bed {d['bed']} "+('reserved.' if status=='Reserved' else 'requested. Waiting for staff approval.'),booking=d['id'])
    return ask()
