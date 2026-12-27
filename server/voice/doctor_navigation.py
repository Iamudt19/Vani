"""Read-only specialty navigation using the configured hospital directory."""
import re

import booking
import care
import language


# Match specialty names, never seed-specific doctor IDs.
SPECIALTIES = (
    ('Gastroenterology', r'gastro|stomach|abdom|digest|पेट|पाचन|pe[ṭt]|pet|ಹೊಟ್ಟೆ', r'gastro'),
    ('Cardiology', r'heart|cardio|दिल|हृदय|dil', r'cardio'),
    ('Neurology', r'neuro|brain|migraine|दिमाग|मस्तिष्क|dimag', r'neuro'),
    ('Orthopedics', r'ortho|bone|joint|हड्डी|जोड़|haddi|घुटन', r'ortho'),
    ('Dermatology', r'dermato|skin|त्वचा|चर्म|खुजली', r'dermato'),
    ('Ophthalmology', r'ophthal|eye|आंख|आँख', r'ophthal'),
    ('ENT', r'ear|nose|throat|ent|कान|नाक|गला', r'\bent\b|otolaryng'),
    ('Dental', r'dent|tooth|teeth|दांत|दाँत', r'dent'),
    ('Pulmonology', r'pulmo|lung|फेफड़', r'pulmo'),
    ('Nephrology', r'nephro|kidney|गुर्द|किडनी', r'nephro'),
    ('Urology', r'urolog|bladder|मूत्र', r'urolog'),
    ('Gynecology', r'gynaec|gynec|स्त्री|महिला', r'gynaec|gynec'),
    ('Pediatrics', r'pediatric|paediatric|child|बच्च|bachch', r'pediatric|paediatric'),
    ('General Physician', r'physician|general doctor|fever|cough|बुखार|खांसी|खाँसी|bukhar|khansi', r'general physician|general medicine'),
)


def specialty(text):
    value = text.casefold()
    for label, words, directory in SPECIALTIES:
        # Hindi word fragments need Unicode matching without ASCII word boundaries.
        patterns = words.split('|')
        if any(re.search(r'\b' + p + r'\w*\b', value) if p.isascii()
               else re.search(p, value) for p in patterns):
            return label, directory
    return None


def answer(question, connection=None):
    """Handle directory questions before pain is classified as a symptom report."""
    q = question.casefold()
    doctor = re.search(r'\b(doctors?|specialists?|physician|kaun\w*|kis)\b|डॉक्टर|डाक्टर|विशेषज्ञ|कौन|किस|ವೈದ್ಯ', q)
    if not doctor:
        return None
    # Explicit booking instructions must still run through the booking engine.
    if re.search(r'\b(book|reserve|schedule|cancel|reschedule)\b|बुक|अपॉइंटमेंट.*(?:कर|चाह)', q):
        return None
    target = specialty(q)
    if connection is None:
        with care.connect(readonly=True) as c:
            return answer(question, c)
    docs = connection.select('doctors', None, order=[('id', 1)]).fetchall()
    normalized = language.normalize(question, '').casefold()
    named = next((d for d in docs if re.search(r'\b' + re.escape(d[1].casefold()) + r'\b', normalized)), None)
    if named and re.search(r'\b(fee|cost|price|timing|time|when|schedule|available)\w*\b|फीस|शुल्क|समय|कब', q):
        # Keep existing live fee, schedule and date filtering in the directory handler.
        return None
    if not target and not named:
        return None
    hi = bool(re.search(r'[\u0900-\u097f]|\b(kaun\w*|kis|liye|dard)\b', q))
    if named:
        matches = [named]
        label = named[2]
    else:
        label, pattern = target
        matches = [d for d in docs if re.search(pattern, d[2], re.I)]
    if matches:
        names = ', '.join(f'Dr {d[1]} ({d[2]})' for d in matches)
        text = (f'{label} के लिए हमारी डॉक्टर सूची में {names} हैं। क्या आप समय या फीस जानना चाहते हैं?'
                if hi else f'Our directory lists {names} for {label}. Would you like timings or consultation fees?')
    else:
        general = [d for d in docs if re.search(r'general physician|general medicine', d[2], re.I)]
        text = (f'हमारी डॉक्टर सूची में {label} विशेषज्ञ उपलब्ध नहीं है।' if hi
                else f'No {label} specialist is listed in our hospital directory.')
        if general:
            names = ', '.join(f'Dr {d[1]} ({d[2]})' for d in general)
            text += (f' शुरुआती परामर्श के लिए {names} सूची में हैं; रिसेप्शन सही विभाग तक पहुँचने में मदद कर सकता है।'
                     if hi else f' For an initial consultation, the directory lists {names}; reception can help arrange the appropriate department.')
        else:
            text += ' कृपया रिसेप्शन से संपर्क करें।' if hi else ' Please contact reception for help finding the appropriate department.'
    return booking.result(text, topic='doctors')
