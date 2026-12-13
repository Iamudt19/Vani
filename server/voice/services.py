"""Scheduled demo services. Called inside the reservation transaction."""
import datetime as dt
import re
import json
import delivery
import care, labs

def setup(c):
    labs.setup(c)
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
    for key,test,dept,patient,t,fee,status in c.execute('SELECT id,test,department,patient,start,fee,status FROM labs ORDER BY start'):
        data['labs'].append([key,test,dept,patient,when(t),fee,status])
    data['ambulances']=[['Vehicle','Driver','Type','Local fare (₹)'],*c.execute('SELECT * FROM ambulances')]
    data['trips']=[['ID','Vehicle','Patient','Pickup','Destination','From','Until','Fare (₹)','status']]
    for key,v,p,a,b,t,end,fee,status in c.execute('SELECT id,vehicle,patient,pickup,destination,start,finish,fee,status FROM trips ORDER BY start'):
        data['trips'].append([key,v,p,a,b,when(t),when(end),fee,status])

def events(c,now):
    for key,test,dept,patient,t in c.execute("SELECT id,test,department,patient,start FROM labs WHERE status='Confirmed' AND start+1800>?",(now,)):
        yield dict(service='Lab',id=key,bed=test,type=dept,patient=patient,arrival=t,departure=t+1800,status='Confirmed')
    for key,name,patient,day,time in c.execute("""SELECT a.id,d.name,a.patient,a.date,a.time
        FROM appointments a JOIN doctors d ON d.id=a.doctor WHERE a.status='Confirmed'"""):
        t=epoch(day,time)
        if t+1800>now:
            yield dict(service='Doctor',id=key,bed='Dr '+name,type='Consultation',patient=patient,arrival=t,departure=t+1800,status='Confirmed')
    for key,v,p,a,b,t,end in c.execute("SELECT id,vehicle,patient,pickup,destination,start,finish FROM trips WHERE status='Confirmed' AND finish>?",(now,)):
        yield dict(service='Ambulance',id=key,bed=v,type=a+' → '+b,patient=p,arrival=t,departure=end,status='Confirmed')

def identify(c,q):
    for doc,alias in zip(c.execute('SELECT * FROM doctors ORDER BY id'),
                         ['heart|cardio','brain|neuro','general physician|general doctor','child|pediatric|paediatric','bone|ortho']):
        if doc[1].lower() in q or re.search(alias,q): return doc

def reference(q):
    m=re.search(r'\b(van|trip|lab|a)\s*-?\s*(\d[\d ]*)',q)
    if not m: return ''
    n=m[2].replace(' ','')
    return 'A'+n.zfill(2) if m[1]=='a' else m[1].upper()+'-'+n

def existing(c,key):
    if key.startswith('LAB-'):
        r=c.execute("SELECT mobile,start,test FROM labs WHERE id=? AND status='Confirmed'",(key,)).fetchone()
        if r:return dict(service='Lab',mobile=r[0],original=r[1],resource=r[2])
        return None
    if key.startswith('VAN-'):
        r=c.execute("""SELECT mobile,arrival,days,bed,status FROM bookings WHERE id=?
            AND status IN ('Reserved','Pending approval')""",(key,)).fetchone()
        if r:return dict(service='Bed',mobile=r[0],original=r[1],days=r[2],resource=r[3],status=r[4])
    elif key.startswith('TRIP-'):
        r=c.execute("SELECT mobile,start,vehicle,pickup,destination FROM trips WHERE id=? AND status='Confirmed'",(key,)).fetchone()
        if r:return dict(service='Ambulance',mobile=r[0],original=r[1],resource=r[2],pickup=r[3],destination=r[4])
    else:
        r=c.execute("""SELECT x.mobile,a.date,a.time,a.doctor FROM appointments a LEFT JOIN appointment_contacts x ON x.id=a.id
            WHERE a.id=? AND a.status='Confirmed'""",(key,)).fetchone()
        if r:return dict(service='Doctor',mobile=r[0],original=epoch(r[1],r[2]),resource=r[3])

def available(c,d,t):
    key=d.get('key','')
    if t==d.get('original'):return False
    if d['service']=='Lab':return labs.available(c,d,t,local(t))
    if d['service']=='Doctor':
        day=local(t)
        _,name,_,week,start,end,fee=c.execute('SELECT * FROM doctors WHERE id=?',(d['resource'],)).fetchone()
        if str(day.weekday()) not in week or not start<=day.hour<end or day.minute not in (0,30):return False
        for ref,time in c.execute("SELECT id,time FROM appointments WHERE doctor=? AND date=? AND status='Confirmed'",(d['resource'],str(day.date()))):
            if ref!=key and abs(epoch(str(day.date()),time)-t)<1800:return False
        d.update(label='Doctor '+name,fee=fee)
    elif d['service']=='Ambulance':
        r=c.execute("""SELECT id,rate FROM ambulances WHERE NOT EXISTS (SELECT 1 FROM trips
           WHERE vehicle=ambulances.id AND status='Confirmed' AND start<? AND finish>? AND id!=?) ORDER BY id LIMIT 1""",(t+3600,t,key)).fetchone()
        if not r:return False
        d.update(resource=r[0],label=f"{r[0]} from {d['pickup']} to {d['destination']}",fee=r[1])
    else:
        r=c.execute("""SELECT daily FROM beds WHERE id=? AND status='Vacant' AND NOT EXISTS
            (SELECT 1 FROM bookings WHERE bed=beds.id AND id!=? AND status IN ('Reserved','On Hold','Admitted','Pending approval')
             AND arrival<? AND departure>?)""",(d['resource'],key,t+d['days']*86400,t)).fetchone()
        if not r:return False
        d.update(label=f"Bed {d['resource']} for {d['days']} days",fee=d['days']*r[0])
    return True

def next_slot(c,d,after):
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
            c.execute(f"UPDATE {table} SET status='Cancelled' WHERE id=?",(key,))
            return key
    checked=dict(d)
    if t<=care.now().timestamp() or not available(c,checked,t):return None
    if checked['resource']!=d['resource'] or checked['fee']!=d['fee']:return None
    if service=='Lab':
        if key:c.execute('UPDATE labs SET start=? WHERE id=?',(t,key))
        else:
            key='LAB-'+str(1001+c.execute('SELECT count(*) FROM labs').fetchone()[0])
            c.execute("INSERT INTO labs VALUES(?,?,?,?,?,?,?,'Confirmed')",(key,d['resource'],d['department'],d['name'],d['mobile'],t,d['fee']))
    elif service=='Doctor':
        day=local(t)
        values=(str(day.date()),day.strftime('%H:%M'))
        if key:c.execute('UPDATE appointments SET date=?,time=? WHERE id=?',(*values,key))
        else:
            key='A%02d'%(1+c.execute('SELECT count(*) FROM appointments').fetchone()[0])
            c.execute("INSERT INTO appointments VALUES(?,?,?,?,?,'Confirmed')",(key,d['name'],d['resource'],*values))
            c.execute('INSERT INTO appointment_contacts VALUES(?,?,?)',(key,d['mobile'],d['fee']))
    elif service=='Ambulance':
        if key:c.execute('UPDATE trips SET vehicle=?,start=?,finish=? WHERE id=?',(d['resource'],t,t+3600,key))
        else:
            key='TRIP-'+str(1001+c.execute('SELECT count(*) FROM trips').fetchone()[0])
            c.execute("INSERT INTO trips VALUES(?,?,?,?,?,?,?,?,?,'Confirmed')",(key,d['resource'],d['name'],d['mobile'],d['pickup'],d['destination'],t,t+3600,d['fee']))
    else:
        c.execute("UPDATE bookings SET arrival=?,departure=? WHERE id=?",(t,t+86400*d['days'],key))
    return key

def route(c,sid,d,q):
    import booking
    now=booking.stamp()
    if not d:
        if re.search(r"\b(don't|dont|never|do not)\b",q):return booking.result('No changes made.')
        if re.search(r'\b(bed|room)\b',q) and not re.search('cancel|reschedule|move|postpone',q):return None
        change=re.search(r'\b(cancel|reschedule|move|postpone)\b',q)
        if change and (reference(q) or re.search('booking|reservation|appointment|ambulance|bed|ride|trip|lab|test',q)):
            d=dict(service='Manage',action='cancel' if change[1]=='cancel' else 'reschedule',step='reference')
        elif (labs.identify(q) or 'lab' in q or 'test' in q) and re.search(r'\b(book|schedule|reserve|want|need|arrange)\b',q):
            d=dict(service='Lab',action='book',step='test')
        elif 'ambulance' in q and re.search('need|want|book|reserve|schedule|send|emergency|urgent|call|arrange',q):
            d=dict(service='Ambulance',action='book',step='purpose')
        elif ('appointment' in q or identify(c,q) or 'doctor' in q) and re.search(r'\b(book|schedule|reserve|see|meet|need|want)\b',q) and not re.match('when|who|how',q):
            d=dict(service='Doctor',action='book',step='doctor')
        else:return None
        if not sid:return booking.result('Start a voice call first.')
    elif q in ('cancel','stop','never mind','no','cancel booking','no thanks'):
        booking.cancel(c,sid)
        return booking.result('Stopped. No changes were made.')
    def finish(text,**extra):
        c.execute('DELETE FROM booking_calls WHERE session=?',(sid,))
        return booking.result(text,**extra)
    def ask(step,text,**extra):
        d['step']=step
        text=booking.conversation.remember(d,text)
        c.execute('INSERT OR REPLACE INTO booking_calls VALUES(?,?,?)',(sid,json.dumps(d),now+booking.TTL))
        return booking.result(text,step=step,service=d['service'],**extra)
    def verify():
        code=delivery.issue(c,sid,d)
        if not code:return ask('mobile','Wait before retrying.',limited=True)
        return ask('otp','Enter the simulated six digit code shown on the caller phone.',otp=code)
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
        if not key:return ask(step,'What is your booking ID? For example, A zero five, VAN 1001, LAB 1001 or TRIP 1001.')
        if c.execute('SELECT 1 FROM sms_bookings WHERE reference=?',(key,)).fetchone() and not delivery.real(c,sid):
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
        return ask('pickup','What is the pickup address? Use a fictional local address.')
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
        if not test:return ask('test','Which test? Blood test, CBC, blood sugar, thyroid, MRI, CT scan, X-ray, ultrasound or ECG?')
        d.update(resource=test)
        if not booking.parse_arrival(q) and not care.date_for(q):return times()
        step='time'
    if step=='doctor':
        doc=identify(c,q)
        if not doc:return ask(step,'Which doctor or specialty? For example, Doctor Sharma or a heart specialist.')
        d.update(resource=doc[0],fee=doc[6])
        if not booking.parse_arrival(q) and not care.date_for(q):return times()
        step='time'
    if step=='time':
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
        if not re.fullmatch(r"[a-zऀ-ॿ][a-zऀ-ॿ '-]{1,59}",name):return ask(step,'Please repeat the patient name.')
        d['name']=name.title()
        return ask('mobile','What is the 10 digit mobile number? Use fictional details.')
    if step=='mobile':
        number=re.sub(r'\D','',q)
        if not re.fullmatch(r'(?:91)?[6-9]\d{9}',number) or (d.get('key') and number[-10:]!=d.get('mobile',number[-10:])):
            return ask(step,'Number not accepted. Please repeat it or say stop.')
        d['mobile']=number[-10:]
        return verify()
    if step=='otp':
        accepted=delivery.check(c,sid,d,q)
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
            c.execute('INSERT OR IGNORE INTO sms_bookings VALUES(?)',(key,))
        if not key:return finish('The booking or availability changed. No changes made. Please start again.')
        verb={'book':'confirmed','cancel':'cancelled','reschedule':'rescheduled'}[d['action']]
        text=f'{key} {verb}.'
        if d['action']!='cancel':
            text+=' '+when(d['start'])+'.'
            if d.get('status')=='Pending approval':text+=' Staff approval still required.'
            if d['service']=='Ambulance':text+=' Demo only. No vehicle was dispatched.'
        return finish(text,booking=key)
