"""Scheduled demo services. Called inside the reservation transaction."""
import datetime as dt
import re
import json
import delivery
import care, labs, waitlist

def setup(c):
    if c.is_mongo:return
    labs.setup(c)
    waitlist.setup(c)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS ambulances(id TEXT PRIMARY KEY,driver TEXT,kind TEXT,rate INTEGER);
    INSERT OR IGNORE INTO ambulances VALUES('AMB01','Ramesh','Standard',1000),('AMB02','Rajesh','Standard',1000);
    CREATE TABLE IF NOT EXISTS trips(id TEXT PRIMARY KEY,vehicle TEXT REFERENCES ambulances,
        patient TEXT,mobile TEXT,pickup TEXT,destination TEXT,start INTEGER,finish INTEGER,fee INTEGER,status TEXT);
    CREATE TABLE IF NOT EXISTS appointment_contacts(id TEXT PRIMARY KEY REFERENCES appointments,mobile TEXT,fee INTEGER);
    """)

def local(t):
    return dt.datetime.fromtimestamp(t,care.now().tzinfo)

def when(t):
    return local(t).strftime('%a %d %b %Y %I:%M %p')

def epoch(day,time):
    return int(dt.datetime.strptime(day+' '+time,'%Y-%m-%d %H:%M').replace(tzinfo=care.now().tzinfo).timestamp())

def records(c,data):
    data['labs']=[['ID','Test','Department','Patient','Start','Fee (₹)','status']]
    for key,test,dept,patient,t,fee,status in c.select('labs', ['id', 'test', 'department', 'patient', 'start', 'fee', 'status'], order=[('start', 1)]):
        data['labs'].append([key,test,dept,patient,when(t),fee,status])
    data['ambulances']=[['Vehicle','Driver','Type','Local fare (₹)'],*c.select('ambulances', None)]
    data['trips']=[['ID','Vehicle','Patient','Pickup','Destination','From','Until','Fare (₹)','status']]
    for key,v,p,a,b,t,end,fee,status in c.select('trips', ['id', 'vehicle', 'patient', 'pickup', 'destination', 'start', 'finish', 'fee', 'status'], order=[('start', 1)]):
        data['trips'].append([key,v,p,a,b,when(t),when(end),fee,status])

def events(c,now):
    for key,test,dept,patient,t in c.select('labs',['id','test','department','patient','start'],{'status':'Confirmed','start':{'$gt':now-1800}}):
        yield dict(service='Lab',id=key,bed=test,type=dept,patient=patient,arrival=t,departure=t+1800,status='Confirmed')
    doctors=dict(c.select('doctors',['id','name']))
    for key,doctor,patient,day,time in c.select('appointments',['id','doctor','patient','date','time'],{'status':'Confirmed'}):
        name=doctors[doctor]
        t=epoch(day,time)
        if t+1800>now:
            yield dict(service='Doctor',id=key,bed='Dr '+name,type='Consultation',patient=patient,arrival=t,departure=t+1800,status='Confirmed')
    for key,v,p,a,b,t,end in c.select('trips', ['id', 'vehicle', 'patient', 'pickup', 'destination', 'start', 'finish'], where={'$and': [{'status': {'$eq': 'Confirmed'}}, {'finish': {'$gt': now}}]}):
        yield dict(service='Ambulance',id=key,bed=v,type=a+' → '+b,patient=p,arrival=t,departure=end,status='Confirmed')

def identify(c,q):
    return care.match_doctor(c.select('doctors', None, order=[('id', 1)]).fetchall(),q)


def start_doctor(sid, question, *, selected_time=None):
    """Start intake without sweeping unrelated reservations and waitlists."""
    import booking
    import storage
    def prepare(c):
        now = booking.stamp()
        d = dict(service='Doctor', action='book', step='doctor')
        if selected_time is None:
            text = 'Which doctor or specialty? For example, Doctor Sharma or a heart specialist.'
        else:
            doc = identify(c, question.casefold())
            if not doc or selected_time <= now:
                return None
            d.update(resource=doc[0], fee=doc[6])
            if not available(c, d, selected_time):
                return None
            d['start'] = selected_time
            d['step'] = 'name'
            text = f"{d['label']} at {when(selected_time)}. What is the patient's full name?"
        text = booking.conversation.remember(d, text)
        return now, d, booking.result(text, step=d['step'], service='Doctor')

    if storage.backend() == 'mongodb':
        # This creates a draft only. Slot allocation is still rechecked at confirmation.
        with care.connect(readonly=True) as c:
            prepared = prepare(c)
        if not prepared:
            return None
        now, state, reply = prepared
        return reply if storage.save_doctor_intake(sid, state, now+booking.TTL, now) else None

    def begin(c):
        now = booking.stamp()
        row = c.select('booking_calls', ['state', 'expires'], {'session': sid}).fetchone()
        if row and row[1] > now:
            state = json.loads(row[0])
            if state.get('step') != 'doctor':
                return None
        prepared = prepare(c)
        if not prepared:
            return None
        now, d, reply = prepared
        c.insert('booking_calls', {'session': sid, 'state': json.dumps(d), 'expires': now+booking.TTL}, replace=True)
        return reply
    return care.transact(begin)

def reference(q):
    m=re.search(r'\b(van|trip|lab|a)\s*-?\s*(\d[\d ]*)',q)
    if not m: return ''
    n=m[2].replace(' ','')
    return 'A'+n.zfill(2) if m[1]=='a' else m[1].upper()+'-'+n

def existing(c,key,*,include_holds=False):
    statuses=['Confirmed']+(['Awaiting payment'] if include_holds else [])
    if key.startswith('LAB-'):
        r=c.select('labs', ['mobile', 'start', 'test'], where={'$and': [{'id': {'$eq': key}}, {'status': {'$in': statuses}}]}).fetchone()
        if r:return dict(service='Lab',mobile=r[0],original=r[1],resource=r[2])
        return None
    if key.startswith('VAN-'):
        r=c.select('bookings', ['mobile', 'arrival', 'days', 'bed', 'status'], where={'$and': [{'id': {'$eq': key}}, {'status': {"$in": ['Reserved', 'Pending approval']+statuses[1:]}}]}).fetchone()
        if r:return dict(service='Bed',mobile=r[0],original=r[1],days=r[2],resource=r[3],status=r[4])
    elif key.startswith('TRIP-'):
        r=c.select('trips', ['mobile', 'start', 'vehicle', 'pickup', 'destination'], where={'$and': [{'id': {'$eq': key}}, {'status': {'$in': statuses}}]}).fetchone()
        if r:return dict(service='Ambulance',mobile=r[0],original=r[1],resource=r[2],pickup=r[3],destination=r[4])
    else:
        r=c.select('appointments',['date','time','doctor'],{'id':key,'status':{'$in':statuses}}).fetchone()
        contact=c.select('appointment_contacts',['mobile'],{'id':key}).fetchone()
        if r:return dict(service='Doctor',mobile=contact[0] if contact else None,original=epoch(r[0],r[1]),resource=r[2])

def available(c,d,t):
    key=d.get('key','')
    if t==d.get('original'):return False
    if waitlist.held(c,d,t):return False
    if d['service']=='Lab':return labs.available(c,d,t,local(t))
    if d['service']=='Doctor':
        day=local(t)
        _,name,_,week,start,end,fee=c.select('doctors', None, where={'id': {'$eq': d['resource']}}).fetchone()
        if str(day.weekday()) not in week or not start<=day.hour<end or day.minute not in (0,30):return False
        for ref,time in c.select('appointments', ['id', 'time'], where={'$and': [{'$and': [{'doctor': {'$eq': d['resource']}}, {'date': {'$eq': str(day.date())}}]}, {'status': {'$in': ['Confirmed','Awaiting payment']}}]}):
            if ref!=key and abs(epoch(str(day.date()),time)-t)<1800:return False
        d.update(label='Doctor '+name,fee=fee)
    elif d['service']=='Ambulance':
        busy={r[0] for r in c.select('trips',['vehicle'],{'status':{'$in':['Confirmed','Awaiting payment']},'start':{'$lt':t+3600},'finish':{'$gt':t},'id':{'$ne':key}})}
        r=next((r for r in c.select('ambulances',['id','rate'],order=[('id',1)]) if r[0] not in busy),None)
        if not r:return False
        d.update(resource=r[0],label=f"{r[0]} from {d['pickup']} to {d['destination']}",fee=r[1])
    else:
        busy=c.select('bookings',['1'],{'bed':d['resource'],'id':{'$ne':key},'status':{'$in':['Reserved','Awaiting payment','On Hold','Admitted','Pending approval']},
            'arrival':{'$lt':t+d['days']*86400},'departure':{'$gt':t}}).fetchone()
        r=None if busy else c.select('beds',['daily'],{'id':d['resource'],'status':'Vacant'}).fetchone()
        if not r:return False
        d.update(label=f"Bed {d['resource']} for {d['days']} days",fee=d['days']*r[0])
    return True

def next_slot(c,d,after):
    if d['service']=='Doctor':
        doctor=c.select('doctors',where={'id':d['resource']}).fetchone()
        if not doctor:return
        key,name,_,week,start,end,fee=doctor
        dates=[local(after).date()+dt.timedelta(days=i) for i in range(16)]
        busy={epoch(day,clock) for day,clock,ref in c.select('appointments',['date','time','id'],
            {'doctor':key,'date':{'$in':list(map(str,dates))},'status':{'$in':['Confirmed','Awaiting payment']}})
            if ref!=d.get('key')}
        slots=dict(c.select('waitlist_slots',['id','start'],{'service':'Doctor','resource':key,
            'start':{'$gt':after,'$lt':after+15*86400}}))
        if slots:
            busy.update(slots[slot] for slot,alert in c.select('waitlist_alerts',['slot','id'],
                {'slot':{'$in':list(slots)},'status':'Offered','expires':{'$gt':int(care.now().timestamp())}})
                if alert!=d.get('_waitlist_offer'))
        for day in dates:
            if str(day.weekday()) not in week:continue
            for hour in range(start,end):
                for minute in (0,30):
                    t=epoch(str(day),f'{hour:02}:{minute:02}')
                    if after<t<after+15*86400 and t!=d.get('original') and t not in busy:
                        d.update(label='Doctor '+name,fee=fee)
                        return t
        return
    if d['service']=='Lab':
        name=d['resource']
        dept=labs.TESTS[name][0]
        deps=dict(care._cached_rows(c,'departments',60))
        hours=deps.get(dept)
        if not hours:return
        h_start,h_end=map(care.hour,hours.lower().split(' to '))
        svcs=dict(care._cached_rows(c,'services',60))
        fee=svcs.get(name)
        if fee is None:return
        busy={r[0] for r in c.select('labs',['start'],{
            'department':dept,'start':{'$gt':after,'$lt':after+15*86400},
            'status':{'$in':['Confirmed','Awaiting payment']}})}
        slots={sid:st for sid,st,res in c.select('waitlist_slots',['id','start','resource'],{
            'service':'Lab','start':{'$gt':after,'$lt':after+15*86400}})
            if res in labs.TESTS and labs.TESTS[res][0]==dept}
        if slots:
            busy.update(slots[slot] for slot,alert in c.select('waitlist_alerts',['slot','id'],
                {'slot':{'$in':list(slots)},'status':'Offered','expires':{'$gt':int(care.now().timestamp())}})
                if alert!=d.get('_waitlist_offer'))
        for t in range((after//1800+1)*1800,after+15*86400,1800):
            day=local(t)
            if day.minute not in (0,30) or not h_start<=day.hour<h_end:continue
            if t!=d.get('original') and t not in busy:
                d.update(label=f'{name} at {dept}',department=dept,fee=fee)
                return t
        return
    for t in range((after//1800+1)*1800,after+15*86400,1800):
        if available(c,d,t):return t

def apply(c,d):
    # Caller holds BEGIN IMMEDIATE. Recheck before replacing the original slot.
    key=d.get('key')
    t=d.get('start')
    service=d['service']
    if key:
        old=existing(c,key)
        if old and service!='Bed' and old['original']<=care.now().timestamp():return None
        if not old or old['original']!=d['original'] or old['mobile']!=d['mobile']:
            return None
        if d['action']=='cancel':
            table={'Lab':'labs','Doctor':'appointments','Bed':'bookings','Ambulance':'trips'}[service]
            c.update(table,{'status':'Cancelled'},{'id':key})
            waitlist.release(c,service,old['resource'],old['original'],key)
            return key
    checked=dict(d)
    if t<=care.now().timestamp() or not available(c,checked,t):return None
    if checked['resource']!=d['resource'] or checked['fee']!=d['fee']:return None
    if service=='Lab':
        if key:c.update('labs', {'start': t}, {'id': {'$eq': key}})
        else:
            key='LAB-'+str(1001+c.select('labs', ['count(*)']).fetchone()[0])
            c.insert('labs', {'id': key, 'test': d['resource'], 'department': d['department'], 'patient': d['name'], 'mobile': d['mobile'], 'start': t, 'fee': d['fee'], 'status': 'Confirmed'})
    elif service=='Doctor':
        day=local(t)
        values=(str(day.date()),day.strftime('%H:%M'))
        if key:c.update('appointments',dict(date=values[0],time=values[1]),{'id':key})
        else:
            key='A%02d'%(1+c.select('appointments', ['count(*)']).fetchone()[0])
            c.insert('appointments',dict(id=key,patient=d['name'],doctor=d['resource'],date=values[0],time=values[1],status='Confirmed'))
            c.insert('appointment_contacts', {'id': key, 'mobile': d['mobile'], 'fee': d['fee']})
    elif service=='Ambulance':
        if key:c.update('trips', {'vehicle': d['resource'], 'start': t, 'finish': t+3600}, {'id': {'$eq': key}})
        else:
            key='TRIP-'+str(1001+c.select('trips', ['count(*)']).fetchone()[0])
            c.insert('trips', {'id': key, 'vehicle': d['resource'], 'patient': d['name'], 'mobile': d['mobile'], 'pickup': d['pickup'], 'destination': d['destination'], 'start': t, 'finish': t+3600, 'fee': d['fee'], 'status': 'Confirmed'})
    else:
        c.update('bookings', {'arrival': t, 'departure': t+86400*d['days']}, {'id': {'$eq': key}})
    if d.get('key'):
        waitlist.release(c,service,old['resource'],old['original'],key)
    return key

def route(c,sid,d,q,approved=None):
    import booking
    now=booking.stamp()
    if not d:
        if re.search(r"\b(don't|dont|never|do not)\b",q):return booking.result('No changes made.')
        if re.search(r'\b(bed|room)\b',q) and not re.search('cancel|reschedule|move|postpone',q):return None
        change=re.search(r'\b(cancel|reschedule|move|postpone)\b',q)
        if change and (reference(q) or re.search('booking|reservation|appointment|ambulance|bed|ride|trip|lab|test',q)):
            d=dict(service='Manage',action='cancel' if change[1]=='cancel' else 'reschedule',step='reference')
        elif (labs.identify(q) or re.search(r'\b(lab|tests?)\b', q)) and re.search(r'\b(book|schedule|reserve|want|need|arrange)\b',q):
            d=dict(service='Lab',action='book',step='test')
        elif 'ambulance' in q and re.search('need|want|book|reserve|schedule|send|emergency|urgent|call|arrange',q):
            d=dict(service='Ambulance',action='book',step='purpose')
        elif ('appointment' in q or identify(c,q) or 'doctor' in q) and re.search(r'\b(book|schedule|reserve|see|meet|need|want)\b',q) and not re.match('when|who|how',q):
            d=dict(service='Doctor',action='book',step='doctor')
        else:return None
        if not sid:return booking.result('Start a voice call first.')
        preferred=care.date_for(q)
        if preferred:d['preferred_day']=str(preferred)
    elif q in ('cancel','stop','never mind','no','cancel booking','no thanks'):
        booking.cancel(c,sid)
        return booking.result('Stopped. No changes were made.')
    def finish(text,**extra):
        c.delete('booking_calls', {'session': {'$eq': sid}})
        return booking.result(text,**extra)
    def ask(step,text,**extra):
        d['step']=step
        text=booking.conversation.remember(d,text)
        c.insert('booking_calls', {'session': sid, 'state': json.dumps(d), 'expires': now+booking.TTL}, replace=True)
        return booking.result(text,step=step,service=d['service'],**extra)
    def verify():
        code=delivery.issue(c,sid,d)
        if not code:return ask('mobile','Wait before retrying.',limited=True)
        return ask('otp','Please enter the six-digit code shown in the caller panel.',otp=code)
    def review():
        if d['action']=='cancel':text=f"Cancel {d['key']} for {when(d['original'])}?"
        else:
            text=f"{d.get('key',d.get('name',''))}. {d['label']}, {when(d['start'])}. Estimated charge {d['fee']} rupees."
        return ask('confirm',text+' Say confirm to proceed or stop to leave things unchanged.',verified=True)
    def times(prefix=''):
        if d['service'] in ('Doctor','Lab'):
            candidate=next_slot(c,d,now)
            if candidate:
                d['offer']=candidate
                return ask('time',prefix+f"Next opening with {d['label']} is {when(candidate)}. Say yes or give another day and time.")
        return ask('time',prefix+'Give a future date and time in India, like tomorrow at 10 AM.')
    step=d['step']
    if d['service']=='Ambulance' and re.search(r'\b(emergency|urgent|immediately|asap)\b',q) and not re.search(r'non[ -]?emergency|not an emergency',q):
        return finish('This demo cannot send an ambulance. Contact local emergency services immediately.')
    if step=='reference':
        key=reference(q)
        if not key:return ask(step,'What is your booking ID? You can find it in your booking confirmation. Please read the letters and digits one at a time.')
        if c.select('sms_bookings', ['1'], where={'reference': {'$eq': key}}).fetchone() and not delivery.real(c,sid):
            return finish('Start a new call with real SMS enabled to manage this booking.')
        old=existing(c,key)
        if not old:return finish('No active reservation found for that ID.')
        if not old['mobile']:return finish('This older appointment has no verified mobile. Please use the reception dashboard.')
        if old['service']!='Bed' and old['original']<=now:return finish('That service has already started. Contact reception.')
        d.update(old,key=key)
        return ask('mobile','Please provide the mobile number used for the booking.')
    if step=='purpose':
        if not care.date_for(q) and not re.search('scheduled|non[ -]?emergency|not an emergency|later|routine',q):
            return ask(step,'Is this a scheduled pickup or an emergency? This demo cannot dispatch vehicles. For emergencies, contact local emergency services immediately.')
        if care.date_for(q):
            d['pickup_day']=str(care.date_for(q))
            d['requested_time']=booking.parse_arrival(q)
        return ask('pickup','Where should the ambulance pick you up?')
    if step=='pickup':
        if len(q)<3:return ask(step,'Please repeat the pickup address.')
        d['pickup']=q[:80].title()
        return ask('destination','What is your destination?')
    if step=='destination':
        if len(q)<3 or q.title()==d['pickup']:return ask(step,'Please give a different destination.')
        d['destination']=q[:80].title()
        if not d.get('requested_time'):
            return times('Standard trips reserve one hour and cost 1000 rupees. ')
        step='time'
        q='requested'
    if step=='test':
        test=labs.identify(q)
        if not test:return ask('test','Which test would you like to book? Please use the test name on your referral. This step is for diagnostic tests; a doctor consultation is a separate booking.')
        d.update(resource=test)
        if not booking.parse_arrival(q) and not care.date_for(q):return times()
        step='time'
    if step=='doctor':
        doc=identify(c,q)
        if not doc:return ask(step,'Which doctor or specialty? For example, Doctor Sharma or a heart specialist.')
        d.update(resource=doc[0],fee=doc[6])
        if d.get('preferred_day') and not care.date_for(q):q+=' '+d['preferred_day']
        if not booking.parse_arrival(q) and not care.date_for(q):return times()
        step='time'
    if step=='time':
        if len(re.findall(r'\b\d{1,2}(?::\d\d)?\s*[ap]\.?m',q,re.I))>1:
            return ask('time','I heard more than one time. Which single time do you prefer?')
        if d.get('preferred_day') and not care.date_for(q) and care.hour(q) is not None:
            q=d['preferred_day']+' '+q
        if d.get('pickup_day') and not care.date_for(q) and care.hour(q)!=None and not re.search(r'\d{4}-\d{2}-\d{2}',q):
            q=d['pickup_day']+' '+q
        t=d.pop('requested_time',None) if q=='requested' else d.get('offer') if q in ('yes','yes please','ok','okay','next available') else booking.parse_arrival(q)
        if not t and d['service'] in ('Doctor','Lab') and care.date_for(q) and care.hour(q) is None:
            day=care.date_for(q)
            first=next_slot(c,d,max(now,epoch(str(day),'00:00')-1))
            if first and local(first).date()==day:
                d['offer']=first
                return ask('time',f"First available is {when(first)}. Say yes or give another day and time.")
        if not t or t<=now or not available(c,d,t):return times('Unavailable. ')
        d['start']=t
        if d['action']=='reschedule':return review()
        return ask('name',f"{d['label']} at {when(t)}. What is the patient's full name?")
    if step=='name':
        name=re.sub(r"^(?:my name is|patient name is|the patient is|i am) ",'',q)
        if not re.fullmatch(r"[a-zऀ-ॿಅ-ೣ][a-zऀ-ॿಅ-ೣ '-]{1,59}",name):return ask(step,'Please repeat the patient name.')
        d['name']=name.title()
        return ask('mobile','What’s your 10-digit mobile number?')
    if step=='mobile':
        number=re.sub(r'\D','',q)
        if not re.fullmatch(r'(?:91)?[6-9]\d{9}',number) or (d.get('key') and number[-10:]!=d.get('mobile',number[-10:])):
            return ask(step,'Number not accepted. Please repeat it or say stop.')
        d['mobile']=number[-10:]
        return verify()
    if step=='otp':
        accepted=delivery.check(c,sid,d,q,approved)
        if accepted is None:
            d['step']='mobile'
            d.pop('code',None)
            return ask('mobile','Please verify your mobile again.')
        if not accepted:return ask(step,'Wrong code. Try the code shown on the caller phone.')
        d.pop('code')
        if d['action']=='reschedule':
            response=times('Verified. ')
            response['verified']=True
            return response
        return review()
    if step=='confirm':
        if q not in ('yes','confirm','yes confirm','yes please','yes confirm it','confirm it'):return review()
        if delivery.real(c,sid) and not delivery.verified(c,sid,d['mobile']):
            return ask('mobile','Please verify your mobile again.')
        key=apply(c,d)
        if key and delivery.real(c,sid):
            c.insert('sms_bookings', {'reference': key}, ignore=True)
        if not key:return finish('The booking or availability changed. No changes made. Please start again.')
        verb={'book':'confirmed','cancel':'cancelled','reschedule':'rescheduled'}[d['action']]
        text=f'{key} {verb}.'
        if d['action']!='cancel':
            text+=' '+when(d['start'])+'.'
            if d.get('status')=='Pending approval':text+=' Staff approval still required.'
            if d['service']=='Ambulance':text+=' Demo only. No vehicle was dispatched.'
        return finish(text,booking=key)
