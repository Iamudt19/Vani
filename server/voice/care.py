import datetime as dt
import json, os, re, sqlite3, urllib.request
from contextlib import nullcontext
from pathlib import Path
from zoneinfo import ZoneInfo
import storage

db = Path(__file__).with_name('careplus.sqlite')
days = 'Monday Tuesday Wednesday Thursday Friday Saturday Sunday'.split()
def now():
    return dt.datetime.now(ZoneInfo('Asia/Kolkata'))

def connect(readonly=False, guards=None):
    return storage.connect(db, readonly=readonly, guards=guards)


def transact(callback, *, guards=None, max_attempts=8, timeout=5.0):
    """Replay database-only work on a fresh transaction after transient errors."""
    return storage.run_transaction(db, callback, guards=guards,
                                   max_attempts=max_attempts, timeout=timeout)

def setup():
    if storage.backend() == 'mongodb':
        target = storage.database()
        storage.ensure_mongo_schema(target)
        if not target['_vani_meta'].find_one({'_id': 'migration:careplus'}):
            raise RuntimeError('Initialize MongoDB first: .venv/bin/python scripts/migrate_mongodb.py')
        return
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
            c.insert('appointments', {'id': f'A0{i+1}', 'patient': name, 'doctor': f'D0{doc}', 'date': str(monday+dt.timedelta(days=i)), 'time': f'{h}:00', 'status': 'Cancelled' if i==3 else 'Confirmed'})

def clock(h):
    return f"{h%12 or 12} {'AM' if h<12 else 'PM'}"

def schedule(indices):
    return ', '.join(days[int(i)][:3] for i in indices)

tables = 'hospital doctors nurses beds patients departments services appointments'.split()
def records(c):
    data = {}
    for name in tables:
        cur = c.select(name)
        data[name] = [[col[0] for col in cur.description]] + [list(row) for row in cur]
    for row in data['doctors'][1:]:
        row[3:6] = [schedule(row[3]), clock(row[4]), clock(row[5])]
    for row in data['appointments'][1:]:
        row[3] = dt.date.fromisoformat(row[3]).strftime('%a %d %b %Y')
    return data

def lookup(q):
    if (os.getenv('RENDER') or os.getenv('PORT')) and os.getenv('VANI_OLLAMA_ENABLED','false').lower()!='true':
        return 'unknown'
    choices=['identity','beds','free','used','doctors','hospital','nurses','patients','appointments','departments','services','unknown']
    body=dict(model='qwen3:1.7b',think=False,stream=False,options={'temperature':0,'num_ctx':2048},
              prompt='Classify only the caller’s request. identity means which hospital they reached. free means space for a patient or vacant beds. used means occupied beds. For unrelated speech or unclear requests choose unknown. Question: '+q,
              format={'type':'string','enum':choices})
    try:
        req=urllib.request.Request('http://127.0.0.1:11434/api/generate',json.dumps(body).encode())
        with urllib.request.urlopen(req,timeout=4) as r:
            choice=json.loads(json.load(r)['response'])
            return choice if choice in choices else 'unknown'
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

def match_doctor(docs,q):
    aliases = {
        'D01':'heart|cardio', 'D02':'neuro|brain', 'D03':'physician|general doctor',
        'D04':'pediatric|paediatric|child', 'D05':'ortho|bone',
        'D06':'skin|dermatology', 'D07':'eye|ophthalmology', 'D08':'ear|nose|throat|ent',
        'D09':'dental|tooth|teeth', 'D10':'lung|lungs|pulmonology',
        'D11':'stomach|gastroenterology', 'D12':'diabetes|endocrinology',
        'D13':'urology|bladder', 'D14':'kidney|nephrology', 'D15':'gynaecologist|gynecology',
    }
    doc=next((d for d in docs if re.search(r"\b"+re.escape(d[1].lower())+r"(?:'s|s)?\b",q)),None)
    if not doc and 'kidney function' not in q:
        doc=next((d for d in docs if d[2].lower() in q or
                  re.search(r'\b(?:'+aliases.get(d[0],r'(?!)')+r')\b',q)),None)
    return doc


_STATIC_CACHE = {}


def _cached_rows(c, table, ttl=60):
    import time
    now = time.monotonic()
    source = getattr(c,'db',None) if storage.backend()=='mongodb' else str(db)
    hit = _STATIC_CACHE.get(table)
    if hit and hit[0] > now and hit[2] == source:
        return hit[1]
    rows = list(c.select(table, None))
    _STATIC_CACHE[table] = (now + ttl, rows, source)
    return rows


def answer(question,previous='',readonly=False,connection=None,public=False):
    q=re.sub(r'[.,!?₹]','',question.lower()).replace('i c u','icu').replace('x-ray','xray').replace('x ray','xray')
    q=re.sub(r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\b",lambda m:str('zero one two three four five six seven eight nine ten'.split().index(m[0])),q)
    q=' '.join(q.split()).replace('i c u','icu').replace('m r i','mri')
    q=re.sub(r'\b([ap]) m\b',r'\1m',q)
    q=re.sub(r'^(?:(?:can|could|would) you )?(?:please )?','',q)
    source='MongoDB' if storage.backend() == 'mongodb' else 'SQLite'
    def say(msg,topic=''):
        return dict(reply=msg,topic=topic,source=source)
    def private():
        return say('Please contact reception for patient records. To protect patient privacy, '
                   'confidential information requires identity verification and appropriate authorization. '
                   'A name and phone number alone do not establish authorization to access someone else\'s records.')
    # Public information access never grants staff mutation privileges. The
    # data policy also applies after topic resolution, including previous-topic
    # hints and local classifier output; wording alone is not authorization.
    readonly = readonly or public
    writing=re.match(r'^(book|reserve|cancel|make|release|change|set|update|add)\b',q)
    owner = nullcontext(connection) if connection is not None else connect(readonly=readonly or not writing)
    with owner as c:
        if readonly and writing:
            if re.match(r'^(book|reserve)\b',q):
                return say('Did you want to book a bed, doctor appointment, lab test, or ambulance?')
            return say('Please ask a hospital information question.')
        def identity():
            info=dict(_cached_rows(c,'hospital',60))
            return say(f"You're speaking with {info['Hospital']} in {info['Location']}. How can I help?",'hospital')
        if re.search(r'(?:what|which) hospital (?:is this|am i|are you|i am|have i)|^(?:hello )?(?:what|which) hospital$|hospital.{0,18}name|name of (?:this |the |your )?hospital|who am i (?:speaking|talking)|where have i called|who (?:did|have) i (?:just )?(?:call|called|reach|reached)|who is this|whom am i talking|hospital.*(?:naam|नाम)|(?:कौन|किस|kaun|kis|kon).*hospital',q) or q in ('hello','hi','hey','namaste','नमस्ते','who are you'):
            return identity()
        if writing: c.execute('BEGIN IMMEDIATE')
        docs=_cached_rows(c,'doctors',60) if not writing else c.select('doctors', None).fetchall()
        doc=match_doctor(docs,q) if not re.search('department|hours|open|close',q) else None
        kind=next((k for k in ('ICU','General','Private','Emergency') if k.lower() in q),None)
        if writing:
            if 'bed' in q or 'room' in q:
                return say('Use the call to reserve a bed, or the staff dashboard for discharge and cleaning.')
            m=re.fullmatch(r"(?:change|set|update) (?:dr |doctor )?([a-z]+)(?:'s|’s|s)? (?:consultation )?fee to (\d{1,6})(?: rupees)?",q)
            if m and doc and m[1] in (doc[1].lower(),doc[1].lower()+'s'):
                c.update('doctors', {'fee': int(m[2])}, {'id': {'$eq': doc[0]}})
                return say(f'Doctor {doc[1]} now charges {m[2]} rupees.')
            if q.startswith('add') and 'nurse' in q:
                m=re.fullmatch(r'add (?:a )?(?:new )?nurse (?:named )?([a-z]+) (?:to |in )?(icu|general|emergency) (?:on |for )?(?:the )?(night|morning|evening)(?: shift)?',q)
                if not m: return say('Please say the name, department and shift. For example, add nurse Maya to ICU on night shift.')
                name=m[1].title()
                if c.select('nurses', ['1'], where={'name': {'$eq': name}}).fetchone(): return say('That nurse is already listed.')
                add_nurse(c,name,kind,m[3].title())
                return say(f'Added nurse {name} to the {kind} {m[3]} shift.')
            return say('Please check the command. No changes made.')
        def has(pattern): return re.search(pattern,q)
        date=date_for(q)
        topic=''
        if has('upcoming|future') and has('reserv|book'):
            if public:
                return private()
            import booking
            upcoming=[r for r in booking.schedule(c) if r['arrival']>booking.stamp() and r['status']=='Reserved'
                      and (not kind or kind==r['type'])]
            if not upcoming: return say('No upcoming confirmed reservations.')
            first=upcoming[0]
            return say(f"{len(upcoming)} upcoming confirmed reservation{'s' if len(upcoming)!=1 else ''}. Next is {first['bed']} from {booking.display(first['arrival'])} to {booking.display(first['departure'])}.")
        import labs
        test=labs.identify(q)
        if not writing and not doc and has('cost|price|fee|charge|how much|rate|combined'):
            prices=dict(c.select('services', None))
            terms=re.sub(r'\blipid profile\b','lipid panel',q)
            terms=re.sub(r'\blft\b','liver function test',terms)
            terms=re.sub(r'\bkft\b','kidney function test',terms)
            matches=[name for name in prices if re.search(r'\b'+re.escape(name.lower().replace('-',''))+r'\b',terms)]
            if matches and not has(r'\band\b|combined'):
                return say(f'{matches[0]} costs {prices[matches[0]]} rupees.','services')
            if len(matches)>1:
                return say(' and '.join(matches)+f'. Total cost is {sum(prices[k] for k in matches)} rupees.','services')
        if test and has('cost|price|fee|charge|how much') and not has(' and |combined'):
            if test not in prices:
                return say(f'No price is listed for {test}.','services')
            fee=prices[test]
            return say(f'{test} costs {fee} rupees.')
        if has('lab bookings|lab appointments|lab tests booked'):
            if public:
                return private()
            total=c.select('labs', ['count(*)'], where={'status': {'$eq': 'Confirmed'}}).fetchone()[0]
            return say(f'{total} lab bookings.')
        if has(r'capacity for|space for|room for|can you accommodate|take another patient'): topic='free'
        elif 'nurs' in q: topic='nurses'
        elif 'appointment' in q: topic='appointments'
        elif has('visitor|visiting|visit hours|visit a patient'): topic='hospital'
        elif doc or has('doctor|specialist|who works|who is working'): topic='doctors'
        elif has('bed|room|vacan|occupied|occupancy|filled|empty|free|taken|up for grabs') or (previous in ('beds','used','free') and 'available' in q): topic='beds'
        elif has(r'\bpatients?\b|how many inpatients'): topic='patients'
        elif has('department|pharmacy|pathology|lab|radiology|billing|icu|emergency|physiotherapy|dermatology|ophthalmology|dental') or ('blood test' in q and (hour(q)!=None or has('when|time'))): topic='departments'
        elif has('blood test|xray|ecg|ultrasound|mri|ct scan|ambulance'): topic='services'
        elif has('hospital|open|close|closing|lunch|visit|registration|located|opd|address|timing|when should i come'): topic='hospital'
        elif previous and (date or has(r'^(which ones?|available|how many|what about (now|today|tomorrow))$')): topic=previous
        elif date: topic='doctors'
        else:
            topic=lookup(q)
            source='qwen3:1.7b'
        if public and topic in ('appointments','patients'):
            return private()
        if topic=='identity':return identity()
        if topic in ('beds','free','used'):
            import booking
            date=date_for(q)
            if date:
                h=hour(q)
                at=dt.datetime.combine(date,dt.time(),now().tzinfo)+dt.timedelta(minutes=round((12 if h is None else h)*60))
                if h is None and date==now().date(): at=now()
                rows=booking.beds(c,kind,int(at.timestamp()))
            elif has('vacan|physically|empty|unoccupied'):
                physical=list(booking.overview(c,kind))
                n=sum(r[5]=='Vacant' and r[4]!='Vacant' for r in physical)
                vacant=sum(r[5]=='Vacant' for r in physical)
                return say(f'{vacant} beds are vacant right now.'+(f' {n} with reservations or holds. Ask about a specific arrival time.' if n else ''),'free')
            else:
                rows=booking.beds(c,kind)
            if has('reserved|on hold|cleaning|booked'):
                status='On Hold' if 'on hold' in q else 'Cleaning' if 'cleaning' in q else 'Reserved'
                return say(f'{sum(row[4]==status for row in rows)} beds {status.lower()}.')
            if kind and has('cost|price|charge|afford|rupee|per day'):
                n=has(r'(\d+) (days?|nights?)')
                total=rows[0][3]*(int(n[1]) if n else 1)
                budget=has(r'(?:only|have|budget of) (\d+)')
                return say(('That exceeds your budget. ' if budget and int(budget[1])<total else '')+f'The {kind} bed charge is {total} rupees.')
            if has('percent|occupancy'):
                return say(f'Bed occupancy is {100*sum(b[4]=="Occupied" for b in rows)/len(rows):g} percent.')
            if has('vacan|unoccupied|empty|free|available|up for grabs|nobody|no patients|without patients|space for|room for|beds? left'): topic='free'
            elif has('occupied|filled|taken|in use|booked'): topic='used'
            if topic=='beds': return say(f'There are {len(rows)} beds.','beds')
            status='Vacant' if topic=='free' else 'Occupied'
            ids=[str(int(b[0][1:])) for b in rows if b[4]==status]
            if not ids and topic=='free': return say('All '+(kind+' ' if kind else '')+'beds are full.',topic)
            show_ids = not public or bool(has('which|bed numbers?|bed ids?'))
            return say(f'{len(ids)} '+('bed is ' if len(ids)==1 else 'beds are ')+status.lower()+('. Bed number '+', '.join(ids) if ids and show_ids else '')+'.',topic)
        if topic=='doctors':
            if has('most expensive|highest'): doc=max(docs,key=lambda d:d[6])
            if has('cheapest|lowest'): doc=min(docs,key=lambda d:d[6])
            found=[d for d in docs if (not doc or d==doc) and (not date or str(date.weekday()) in d[3])]
            if not found: return say('No matching doctor is scheduled that day.','doctors')
            if public and has('how many|number of|count of'):
                return say(f'{len(found)} doctors '+('scheduled that day.' if date else 'listed.'),'doctors')
            if doc:
                _,name,spec,w,a,b,fee=doc
                return say(f'Doctor {name}, {spec}, works on '+', '.join(days[int(i)] for i in w)+f' from {clock(a)} to {clock(b)}. Consultation costs {fee} rupees.','doctors')
            if date:
                return say(f'{len(found)} doctors scheduled. '+' '.join(f'{d[1]} from {clock(d[4])} to {clock(d[5])}.' for d in found),'doctors')
            return say(f'{len(found)} doctors scheduled. '+', '.join(d[1] for d in found)+'.','doctors')
        if topic=='nurses':
            rows=[r for r in c.select('nurses', None) if (not kind or r[2]==kind) and (not has('morning|evening|night') or r[3].lower() in q)]
            if public and has('how many|number of|count of'):
                return say(f'{len(rows)} nurses.','nurses')
            return say(f'{len(rows)} nurses. '+', '.join(r[1] for r in rows)+'.','nurses')
        if topic=='patients':
            return say(f"{c.select('patients', ['count(*)'], where={'bed': {"$ne": None}}).fetchone()[0]} patients are admitted.")
        if topic=='appointments':
            rows=[r for r in c.select('appointments', None) if r[5]==('Cancelled' if 'cancel' in q else 'Confirmed') and (not date or r[3]==str(date)) and (not doc or r[2]==doc[0])]
            return say(f'{len(rows)} matching appointments. '+', '.join(r[0] for r in rows))
        if topic=='services':
            services=dict(c.select('services', None))
            items=[k for k in services if k.lower().replace('-','') in q]
            if items: return say(' and '.join(items)+f'. Total cost is {sum(services[k] for k in items)} rupees.'+(' Per local trip.' if 'Ambulance' in items else ''))
            return say(', '.join(services))
        if topic=='departments':
            deps=dict(c.select('departments', None))
            if public and has('how many|number of|count of'):
                return say(f'{len(deps)} departments.','departments')
            for name,hours in deps.items():
                if name.split()[0].lower() in q or (name=='Pathology Lab' and has('blood test|lab')):
                    prefix=''
                    if hour(q) is not None and hours!='24 hours':
                        start,end=map(hour,hours.lower().split(' to '))
                        prefix='Yes. ' if start<=hour(q)<end else 'No. '
                    return say(prefix+name+' is open '+hours+'.')
            return say(f'{len(deps)} departments. '+', '.join(deps))
        if topic=='hospital':
            info=dict(c.select('hospital', None))
            for pat,key in [('visit','Visitors'),('lunch','Lunch'),('registration.*(fee|cost)','Registration fee'),('registration','Last registration'),('location|located|address|where','Location'),('name','Hospital')]:
                if has(pat): return say(key+'. '+info[key]+'.')
            return say('OPD hours are '+info['OPD hours']+', '+info['OPD days']+'. Emergency is open '+info['Emergency']+'.','hospital')
        return say('I could not find verified information to answer that question. '
                   'Please check with hospital reception before relying on a fee, payment requirement or policy.')


def add_nurse(c,name,department,shift):
    sample=c.select('nurses',['shift','hours'],{'shift':shift},limit=1).fetchone()
    if not sample:return False
    number=1+c.select('nurses',['count(*)']).fetchone()[0]
    c.insert('nurses',dict(id=f'N{number:02d}',name=name,department=department,shift=sample[0],hours=sample[1]))
    return True
