import datetime as dt
import json, re, sqlite3, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

db = Path(__file__).with_name('careplus.sqlite')
days = 'Monday Tuesday Wednesday Thursday Friday Saturday Sunday'.split()
def now():
    return dt.datetime.now(ZoneInfo('Asia/Kolkata'))

def connect():
    c = sqlite3.connect(db)
    c.execute('PRAGMA foreign_keys=ON')
    return c

def setup():
    with connect() as c:
        if c.execute('PRAGMA user_version').fetchone()[0]:
            return
        c.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE hospital(detail TEXT PRIMARY KEY,value TEXT);
        INSERT INTO hospital VALUES ('Hospital','CarePlus Hospital'),('Location','Patna, Bihar'),('OPD days','Monday to Saturday, closed Sunday'),('OPD hours','8 AM to 9 PM'),('Lunch','1 PM to 2 PM'),('Last registration','8:30 PM'),('Registration fee','100 rupees'),('Visitors','4 PM to 6 PM daily'),('Emergency','24 hours every day'),('Ambulance','Available');
        CREATE TABLE doctors(id TEXT PRIMARY KEY,name TEXT,specialty TEXT,weekdays TEXT,start INTEGER,end INTEGER,fee INTEGER);
        INSERT INTO doctors VALUES ('D01','Sharma','Cardiologist','012',9,13,800),('D02','Verma','Neurologist','345',14,18,1000),('D03','Singh','General Physician','012345',8,13,500),('D04','Gupta','Pediatrician','01234',14,19,600),('D05','Kumar','Orthopedic','024',10,13,700);
        CREATE TABLE nurses(id TEXT PRIMARY KEY,name TEXT,department TEXT,shift TEXT,hours TEXT);
        INSERT INTO nurses VALUES ('N01','Priya','General','Morning','6 AM to 2 PM'),('N02','Neha','ICU','Morning','6 AM to 2 PM'),('N03','Anjali','General','Evening','2 PM to 10 PM'),('N04','Pooja','Emergency','Evening','2 PM to 10 PM'),('N05','Riya','ICU','Night','10 PM to 6 AM'),('N06','Sneha','Emergency','Night','10 PM to 6 AM');
        CREATE TABLE beds(id TEXT PRIMARY KEY,type TEXT,room TEXT,daily INTEGER,status TEXT);
        INSERT INTO beds VALUES ('B01','General','101',1000,'Occupied'),('B02','General','101',1000,'Occupied'),('B03','General','102',1000,'Occupied'),('B04','General','102',1000,'Vacant'),('B05','General','103',1000,'Vacant'),('B06','ICU','201',5000,'Occupied'),('B07','ICU','202',5000,'Vacant'),('B08','Private','301',3000,'Occupied'),('B09','Private','302',3000,'Vacant'),('B10','Emergency','001',2000,'Vacant');
        CREATE TABLE patients(id TEXT PRIMARY KEY,name TEXT,age INTEGER,bed TEXT UNIQUE REFERENCES beds,doctor TEXT REFERENCES doctors);
        INSERT INTO patients VALUES ('P01','Rahul Kumar',45,'B01','D01'),('P02','Amit Singh',32,'B02','D03'),('P03','Sunita Devi',51,'B03','D05'),('P04','Rajesh Prasad',62,'B06','D01'),('P05','Kavita Gupta',28,'B08','D02');
        CREATE TABLE departments(name TEXT PRIMARY KEY,hours TEXT);
        INSERT INTO departments VALUES ('General OPD','8 AM to 9 PM'),('Emergency','24 hours'),('ICU','24 hours'),('Pharmacy','8 AM to 10 PM'),('Pathology Lab','7 AM to 6 PM'),('Radiology','9 AM to 5 PM'),('Billing Counter','8 AM to 9 PM');
        CREATE TABLE services(name TEXT PRIMARY KEY,rupees INTEGER);
        INSERT INTO services VALUES ('Blood test',300),('X-ray',500),('ECG',400),('Ultrasound',1200),('MRI',5000),('CT scan',3500),('Ambulance',1000);
        CREATE TABLE appointments(id TEXT PRIMARY KEY,patient TEXT,doctor TEXT REFERENCES doctors,date TEXT,time TEXT,status TEXT);
        CREATE UNIQUE INDEX slot ON appointments(doctor,date,time) WHERE status='Confirmed';
        PRAGMA user_version=1;
        """)
        today = now().date()
        monday = today + dt.timedelta(days=7-today.weekday())
        for i,(name,doc,h) in enumerate([('Rohit',1,10),('Ankit',3,11),('Simran',4,15),('Mohan',2,16)]):
            c.execute('INSERT INTO appointments VALUES(?,?,?,?,?,?)',
                      (f'A0{i+1}',name,f'D0{doc}',str(monday+dt.timedelta(days=i)),f'{h}:00','Cancelled' if i==3 else 'Confirmed'))

def clock(h):
    return f"{h%12 or 12} {'AM' if h<12 else 'PM'}"

def schedule(indices):
    return ', '.join(days[int(i)][:3] for i in indices)

tables = 'hospital doctors nurses beds patients departments services appointments'.split()
def records(c):
    data = {}
    for name in tables:
        cur = c.execute('SELECT * FROM '+name)
        data[name] = [[col[0] for col in cur.description]] + [list(row) for row in cur]
    for row in data['doctors'][1:]:
        row[3:6] = [schedule(row[3]), clock(row[4]), clock(row[5])]
    for row in data['appointments'][1:]:
        row[3] = dt.date.fromisoformat(row[3]).strftime('%a %d %b %Y')
    return data

def lookup(q):
    choices=['beds','free','used','doctors','hospital','nurses','patients','appointments','departments','services','unknown']
    body=dict(model='qwen3:1.7b',think=False,stream=False,options={'temperature':0,'num_ctx':2048},
              prompt='Choose a hospital lookup. free means vacant beds, used means occupied beds. For unrelated questions choose unknown. Question: '+q,
              format={'type':'string','enum':choices})
    try:
        req=urllib.request.Request('http://127.0.0.1:11434/api/generate',json.dumps(body).encode())
        with urllib.request.urlopen(req,timeout=20) as r:
            return json.loads(json.load(r)['response'])
    except (ValueError,OSError,KeyError):
        return 'unknown'

def date_for(q):
    today=now().date()
    if 'today' in q: return today
    if 'tomorrow' in q: return today+dt.timedelta(days=1)
    for i,d in enumerate(days):
        if d.lower() in q:
            return today+dt.timedelta(days=(i-today.weekday())%7)
    return None

def hour(q):
    m=re.search(r'\b(\d{1,2})(?::(\d\d))? *(am|pm|in the evening|in the morning|in the afternoon)\b',q)
    if m and 1<=int(m[1])<=12 and int(m[2] or 0)<60:
        return int(m[1])%12+(12 if m[3] in ('pm','in the evening','in the afternoon') else 0)+int(m[2] or 0)/60

def appointment(c,doc,q):
    if not doc: return 'Please specify the doctor.'
    key,name,_,week,start,end,_=doc
    date=date_for(q)
    h=hour(q)
    if re.search(r'\d{4}-|\bat |\d',q) and h is None:
        return 'Please give a weekday and time, like Monday at 11 AM.'
    if h is not None and (not start<=h<end or h%1):
        return f'Choose an hourly slot from {clock(start)} through {clock(end-1)}.'
    for i in range(15):
        day=date or now().date()+dt.timedelta(days=i)
        if str(day.weekday()) not in week:
            if date: break
            continue
        for slot in range(start,end):
            if h is not None and slot!=h: continue
            if (day,slot)<=(now().date(),now().hour): continue
            args=(key,str(day),f'{slot}:00')
            if c.execute("SELECT 1 FROM appointments WHERE doctor=? AND date=? AND time=? AND status='Confirmed'",args).fetchone(): continue
            code="A%02d"%(1+c.execute('SELECT count(*) FROM appointments').fetchone()[0])
            c.execute("INSERT INTO appointments VALUES(?,'Me',?,?,?,'Confirmed')",(code,*args))
            return f'Appointment {code} booked with Doctor {name} on {day:%A, %B %d} at {clock(slot)}.'
        if date: break
    return 'That slot is unavailable. Please choose another time.'

def answer(question,previous=''):
    q=re.sub(r'[.,!?₹]','',question.lower()).replace('i c u','icu').replace('x-ray','xray').replace('x ray','xray')
    q=re.sub(r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\b",lambda m:str('zero one two three four five six seven eight nine ten'.split().index(m[0])),q)
    q=' '.join(q.split()).replace('i c u','icu').replace('m r i','mri')
    q=re.sub(r'\b([ap]) m\b',r'\1m',q)
    q=re.sub(r'^(?:(?:can|could|would) you )?(?:please )?','',q)
    source='SQLite'
    def say(msg,topic=''):
        return dict(reply=msg,topic=topic,source=source)
    with connect() as c:
        writing=re.match(r'^(book|reserve|cancel|make|release|change|set|update|add)\b',q)
        if writing: c.execute('BEGIN IMMEDIATE')
        docs=c.execute('SELECT * FROM doctors').fetchall()
        aliases=['heart|cardio','neuro|brain','physician|general doctor','pediatric|paediatric|child','ortho|bone']
        doc=next((d for d,a in zip(docs,aliases) if re.search(a+'|'+d[1].lower(),q)),None)
        kind=next((k for k in ('ICU','General','Private','Emergency') if k.lower() in q),None)
        if writing:
            m=re.fullmatch(r'(?:book|reserve) (?:me )?(?:(?:a|an|the|1|available|vacant|hospital|general|private|icu|emergency) )*(?:bed|room)(?: for me)?(?: now)?(?: please)?',q)
            if m:
                row=c.execute("SELECT id FROM beds WHERE status='Vacant' AND (? IS NULL OR type=?) ORDER BY id LIMIT 1",(kind,kind)).fetchone()
                if not row: return say(f'All {kind} beds are full.' if kind else 'All beds are full.')
                c.execute("UPDATE beds SET status='Occupied' WHERE id=?",row)
                return say(f'I booked bed number {int(row[0][1:])} for you.','used')
            m=re.fullmatch(r'(?:make|release) bed (?:number )?b? *(\d+)(?: vacant| free)?',q)
            if m and (q.startswith('release') or q.endswith((' vacant',' free'))):
                key='B%02d'%int(m[1])
                if not c.execute("UPDATE beds SET status='Vacant' WHERE id=? AND status='Occupied'",(key,)).rowcount:
                    return say('That bed is already vacant or does not exist.')
                c.execute('UPDATE patients SET bed=NULL WHERE bed=?',(key,))
                return say(f'{key} is vacant.','free')
            m=re.fullmatch(r'cancel appointment (?:number )?a? *([0-9 ]+)',q)
            if m:
                key='A%02d'%int(m[1].replace(' ',''))
                changed=c.execute("UPDATE appointments SET status='Cancelled' WHERE id=? AND status='Confirmed'",(key,)).rowcount
                return say(f'Appointment {key} cancelled.' if changed else 'No matching confirmed appointment.')
            if re.fullmatch(r'(book|reserve) (?:an? )?appointment with (?:dr |doctor )?[a-z]+(?: (?:for me|on|today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|at|[0-9:]+|am|pm|[0-9:]+[ap]m))*',q):
                return say(appointment(c,doc,q))
            m=re.fullmatch(r"(?:change|set|update) (?:dr |doctor )?([a-z]+)(?:'s|’s|s)? (?:consultation )?fee to (\d{1,6})(?: rupees)?",q)
            if m and doc and m[1] in (doc[1].lower(),doc[1].lower()+'s'):
                c.execute('UPDATE doctors SET fee=? WHERE id=?',(int(m[2]),doc[0]))
                return say(f'Doctor {doc[1]} now charges {m[2]} rupees.')
            if q.startswith('add') and 'nurse' in q:
                m=re.fullmatch(r'add (?:a )?(?:new )?nurse (?:named )?([a-z]+) (?:to |in )?(icu|general|emergency) (?:on |for )?(?:the )?(night|morning|evening)(?: shift)?',q)
                if not m: return say('Please say the name, department and shift. For example, add nurse Maya to ICU on night shift.')
                name=m[1].title()
                if c.execute('SELECT 1 FROM nurses WHERE name=?',(name,)).fetchone(): return say('That nurse is already listed.')
                c.execute("INSERT INTO nurses SELECT printf('N%02d',(SELECT count(*)+1 FROM nurses)),?,?,shift,hours FROM nurses WHERE shift=? LIMIT 1",(name,kind,m[3].title()))
                return say(f'Added nurse {name} to the {kind} {m[3]} shift.')
            return say('Please check the command. No changes made.')
        def has(pattern): return re.search(pattern,q)
        date=date_for(q)
        topic=''
        if 'nurs' in q: topic='nurses'
        elif 'appointment' in q: topic='appointments'
        elif has('visitor|visiting|visit hours|visit a patient'): topic='hospital'
        elif doc or has('doctor|specialist|who works|who is working'): topic='doctors'
        elif has('bed|room|vacan|occupied|occupancy|filled|empty|free|taken|up for grabs') or (previous in ('beds','used','free') and 'available' in q): topic='beds'
        elif 'patient' in q: topic='patients'
        elif has('department|pharmacy|pathology|lab|radiology|billing|icu|emergency') or ('blood test' in q and (hour(q)!=None or has('when|time'))): topic='departments'
        elif has('blood test|xray|ecg|ultrasound|mri|ct scan|ambulance'): topic='services'
        elif has('hospital|open|close|closing|lunch|visit|registration|located|opd|address|timing|when should i come'): topic='hospital'
        elif previous and (date or has('which|available|how many|what about')): topic=previous
        elif date: topic='doctors'
        else:
            topic=lookup(q)
            source='qwen3:1.7b'
        if topic in ('beds','free','used'):
            rows=c.execute('SELECT * FROM beds WHERE ? IS NULL OR type=?',(kind,kind)).fetchall()
            if kind and has('cost|price|charge|afford|rupee|per day'):
                n=has(r'(\d+) (days?|nights?)')
                total=rows[0][3]*(int(n[1]) if n else 1)
                budget=has(r'(?:only|have|budget of) (\d+)')
                return say(('That exceeds your budget. ' if budget and int(budget[1])<total else '')+f'The {kind} bed charge is {total} rupees.')
            if has('percent|occupancy'):
                return say(f'Bed occupancy is {100*sum(b[4]=="Occupied" for b in rows)/len(rows):g} percent.')
            if has('vacan|unoccupied|empty|free|available|up for grabs|nobody|no patients|without patients'): topic='free'
            elif has('occupied|filled|taken|in use|booked'): topic='used'
            if topic=='beds': return say(f'There are {len(rows)} beds.','beds')
            status='Vacant' if topic=='free' else 'Occupied'
            ids=[str(int(b[0][1:])) for b in rows if b[4]==status]
            if not ids and topic=='free': return say('All '+(kind+' ' if kind else '')+'beds are full.',topic)
            return say(f'{len(ids)} '+('bed is ' if len(ids)==1 else 'beds are ')+status.lower()+('. Bed number '+', '.join(ids) if ids else '')+'.',topic)
        if topic=='doctors':
            if has('most expensive|highest'): doc=max(docs,key=lambda d:d[6])
            if has('cheapest|lowest'): doc=min(docs,key=lambda d:d[6])
            found=[d for d in docs if (not doc or d==doc) and (not date or str(date.weekday()) in d[3])]
            if not found: return say('No matching doctor is scheduled that day.','doctors')
            if doc:
                _,name,spec,w,a,b,fee=doc
                return say(f'Doctor {name}, {spec}, works on '+', '.join(days[int(i)] for i in w)+f' from {clock(a)} to {clock(b)}. Consultation costs {fee} rupees.','doctors')
            if date:
                return say(f'{len(found)} doctors scheduled. '+' '.join(f'{d[1]} from {clock(d[4])} to {clock(d[5])}.' for d in found),'doctors')
            return say(f'{len(found)} doctors scheduled. '+', '.join(d[1] for d in found)+'.','doctors')
        if topic=='nurses':
            rows=[r for r in c.execute('SELECT * FROM nurses') if (not kind or r[2]==kind) and (not has('morning|evening|night') or r[3].lower() in q)]
            return say(f'{len(rows)} nurses. '+', '.join(r[1] for r in rows)+'.','nurses')
        if topic=='patients':
            return say(f"{c.execute('SELECT count(*) FROM patients WHERE bed IS NOT NULL').fetchone()[0]} patients are admitted.")
        if topic=='appointments':
            rows=[r for r in c.execute('SELECT * FROM appointments') if r[5]==('Cancelled' if 'cancel' in q else 'Confirmed') and (not date or r[3]==str(date)) and (not doc or r[2]==doc[0])]
            return say(f'{len(rows)} matching appointments. '+', '.join(r[0] for r in rows))
        if topic=='services':
            services=dict(c.execute('SELECT * FROM services'))
            items=[k for k in services if k.lower().replace('-','') in q]
            if items: return say(' and '.join(items)+f'. Total cost is {sum(services[k] for k in items)} rupees.'+(' Per local trip.' if 'Ambulance' in items else ''))
            return say(', '.join(services))
        if topic=='departments':
            deps=dict(c.execute('SELECT * FROM departments'))
            for name,hours in deps.items():
                if name.split()[0].lower() in q or (name=='Pathology Lab' and has('blood test|lab')):
                    prefix=''
                    if hour(q) is not None and hours!='24 hours':
                        start,end=map(hour,hours.lower().split(' to '))
                        prefix='Yes. ' if start<=hour(q)<end else 'No. '
                    return say(prefix+name+' is open '+hours+'.')
            return say(f'{len(deps)} departments. '+', '.join(deps))
        if topic=='hospital':
            info=dict(c.execute('SELECT * FROM hospital'))
            for pat,key in [('visit','Visitors'),('lunch','Lunch'),('registration.*(fee|cost)','Registration fee'),('registration','Last registration'),('location|located|address|where','Location'),('name','Hospital')]:
                if has(pat): return say(key+'. '+info[key]+'.')
            return say('OPD hours are '+info['OPD hours']+', '+info['OPD days']+'. Emergency is open '+info['Emergency']+'.','hospital')
        return say('I could not find that in the hospital database.')
