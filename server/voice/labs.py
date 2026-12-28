"""Demo diagnostic calendar. Each department has one shared half-hour slot."""
import re

# Specific blood tests MUST appear before the generic 'Blood test' fallback
# so phrases like "RBC blood test" or "CBC blood test" resolve accurately.
BLOOD_TEST_PRICES = {
    'CBC': 300,
    'RBC count': 200,
    'Hemoglobin': 150,
    'Platelet count': 200,
    'Blood sugar': 150,
    'HbA1c': 500,
    'Thyroid': 600,
    'Lipid panel': 650,
    'Liver function test': 550,
    'Kidney function test': 600,
    'Vitamin D': 900,
    'Vitamin B12': 750,
    'Dengue test': 800,
    'Malaria test': 350,
    'ESR': 180,
    'Iron profile': 850,
}

TESTS = {
    'CBC': ('Pathology Lab', r'c *b *c|complete blood count'),
    'RBC count': ('Pathology Lab', r'r *b *c(?: count| test)?|red blood cell(?:s| count)?'),
    'Hemoglobin': ('Pathology Lab', r'h(?:a)?emoglobin|\bhb\b(?: test)?'),
    'Platelet count': ('Pathology Lab', r'platelets?(?: count| test)?'),
    'Blood sugar': ('Pathology Lab', r'blood sugar|glucose|sugar test|fasting sugar|random sugar'),
    'HbA1c': ('Pathology Lab', r'hba1c|hb a1c|a1c'),
    'Thyroid': ('Pathology Lab', r'thyroid|tsh|t3|t4'),
    'Lipid panel': ('Pathology Lab', r'lipid (?:panel|profile)|cholesterol(?: test)?'),
    'Liver function test': ('Pathology Lab', r'liver function(?: test)?|\blft\b'),
    'Kidney function test': ('Pathology Lab', r'kidney function(?: test)?|\bkft\b|\brft\b'),
    'Vitamin D': ('Pathology Lab', r'vitamin[- ]?d'),
    'Vitamin B12': ('Pathology Lab', r'vitamin[- ]?b ?12|\bb12\b'),
    'Dengue test': ('Pathology Lab', r'dengue(?: test)?|ns1'),
    'Malaria test': ('Pathology Lab', r'malaria(?: test)?'),
    'ESR': ('Pathology Lab', r'\besr\b|sedimentation rate'),
    'Iron profile': ('Pathology Lab', r'iron (?:profile|panel|test|studies)'),
    'Blood test': ('Pathology Lab', r'blood test|blood work'),
    'MRI': ('Radiology', r'm *r *i'),
    'CT scan': ('Radiology', r'c *t scan'),
    'X-ray': ('Radiology', r'x[- ]?ray'),
    'Ultrasound': ('Radiology', r'ultra ?sound'),
    'ECG': ('General OPD', r'e *c *g'),
}


def seed_services(c):
    """Idempotently add all blood tests to the services table (SQLite & MongoDB)."""
    for name, price in BLOOD_TEST_PRICES.items():
        c.insert('services', dict(name=name, rupees=price), ignore=True)


def setup(c):
    if c.is_mongo:
        return
    c.executescript("""
    CREATE TABLE IF NOT EXISTS labs(
      id TEXT PRIMARY KEY, test TEXT REFERENCES services(name), department TEXT REFERENCES departments(name),
      patient TEXT, mobile TEXT, start INTEGER, fee INTEGER, status TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS lab_slot ON labs(department,start) WHERE status='Confirmed';
    """)
    seed_services(c)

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
    'RBC count': 'No fasting required. Stay hydrated before the blood draw.',
    'Hemoglobin': 'No fasting required. Wear loose sleeves for an easy blood draw.',
    'Platelet count': 'No fasting required. Inform staff if you are taking blood thinners.',
    'HbA1c': 'No fasting required. Bring previous diabetes reports if available.',
    'Thyroid': 'Take your morning sample before thyroid medication if advised by your doctor.',
    'Lipid panel': 'Fast for 10–12 hours (plain water is allowed) for accurate cholesterol results.',
    'Liver function test': 'Avoid alcohol for 24 hours before the test. Fasting 8 hours may be advised.',
    'Kidney function test': 'Stay well hydrated. Bring prior creatinine/kidney reports if available.',
    'Vitamin D': 'No fasting required.',
    'Vitamin B12': 'No fasting required; morning sample is preferred.',
    'Dengue test': 'No fasting required. Inform staff when fever started.',
    'Malaria test': 'No fasting required.',
    'ESR': 'No fasting required.',
    'Iron profile': 'Fast 8–12 hours and give the sample in the morning for accurate iron levels.',
    'Ultrasound': 'For abdominal scan, fast 6 hours. For pelvic scan, drink 3–4 glasses of water 1 hour prior.',
    'MRI': 'Remove all metal objects, watches, jewelry, and inform staff about implants or pacemakers.',
    'CT scan': 'Fast 4 hours if contrast is ordered. Bring previous scans and kidney function reports.',
    'X-ray': 'Remove metal jewelry or zippers from the area being scanned. Inform staff if pregnant.',
    'ECG': 'Avoid heavy lotions or oils on the chest before the test. Wear comfortable clothing.',
}


def prep_note(test_name):
    return PREP_CHECKLIST.get(test_name, '')
