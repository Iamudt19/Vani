"""Demo diagnostic calendar. Each department has one shared half-hour slot."""
import re

TESTS = {
    'Blood test': ('Pathology Lab', r'blood test|blood work'),
    'CBC': ('Pathology Lab', r'c *b *c|complete blood count'),
    'Blood sugar': ('Pathology Lab', r'blood sugar|glucose|sugar test'),
    'Thyroid': ('Pathology Lab', r'thyroid'),
    'MRI': ('Radiology', r'm *r *i'),
    'CT scan': ('Radiology', r'c *t scan'),
    'X-ray': ('Radiology', r'x[- ]?ray'),
    'Ultrasound': ('Radiology', r'ultra ?sound'),
    'ECG': ('General OPD', r'e *c *g'),
}

def setup(c):
    if c.is_mongo:return
    c.executescript("""
    INSERT OR IGNORE INTO services VALUES ('CBC',300),('Blood sugar',150),('Thyroid',600);
    CREATE TABLE IF NOT EXISTS labs(
      id TEXT PRIMARY KEY, test TEXT REFERENCES services(name), department TEXT REFERENCES departments(name),
      patient TEXT, mobile TEXT, start INTEGER, fee INTEGER, status TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS lab_slot ON labs(department,start) WHERE status='Confirmed';
    """)

def identify(q):
    return next((name for name,(_,pattern) in TESTS.items() if re.search(r'\b(?:'+pattern+r')\b',q)),None)

def available(c,d,t,day):
    name=d['resource']
    dept=TESTS[name][0]
    hours=c.select('departments', ['hours'], where={'name': {'$eq': dept}}).fetchone()[0]
    import care
    start,end=map(care.hour,hours.lower().split(' to '))
    if day.minute not in (0,30) or not start<=day.hour<end:return False
    if c.select('labs', ['1'], where={'$and': [{'$and': [{'department': {'$eq': dept}}, {'start': {'$eq': t}}]}, {'status': {'$in':['Confirmed','Awaiting payment']}}]}).fetchone():return False
    fee=c.select('services', ['rupees'], where={'name': {'$eq': name}}).fetchone()[0]
    d.update(label=f'{name} at {dept}',department=dept,fee=fee)
    return True
