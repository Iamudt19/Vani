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
    import care
    name=d['resource']
    dept=TESTS[name][0]
    deps=dict(care._cached_rows(c,'departments',60)) if hasattr(care,'_cached_rows') else dict(c.select('departments',['name','hours']))
    hours=deps[dept]
    start,end=map(care.hour,hours.lower().split(' to '))
    if day.minute not in (0,30) or not start<=day.hour<end:return False
    if c.select('labs', ['1'], where={'$and': [{'$and': [{'department': {'$eq': dept}}, {'start': {'$eq': t}}]}, {'status': {'$in':['Confirmed','Awaiting payment']}}]}).fetchone():return False
    svcs=dict(care._cached_rows(c,'services',60)) if hasattr(care,'_cached_rows') else dict(c.select('services',['name','rupees']))
    fee=svcs[name]
    d.update(label=f'{name} at {dept}',department=dept,fee=fee)
    return True


PREP_CHECKLIST = {
    'Blood sugar': 'Fast for 8–10 hours (plain water is allowed). Bring prior sugar records.',
    'Blood test': 'Stay hydrated with water. Check with your doctor if fasting is required.',
    'CBC': 'No fasting required. Wear loose sleeves for an easy blood draw.',
    'Thyroid': 'Take your morning sample before thyroid medication if advised by your doctor.',
    'Ultrasound': 'For abdominal scan, fast 6 hours. For pelvic scan, drink 3–4 glasses of water 1 hour prior.',
    'MRI': 'Remove all metal objects, watches, jewelry, and inform staff about implants or pacemakers.',
    'CT scan': 'Fast 4 hours if contrast is ordered. Bring previous scans and kidney function reports.',
    'X-ray': 'Remove metal jewelry or zippers from the area being scanned. Inform staff if pregnant.',
    'ECG': 'Avoid heavy lotions or oils on the chest before the test. Wear comfortable clothing.',
}


def prep_note(test_name):
    return PREP_CHECKLIST.get(test_name, '')
