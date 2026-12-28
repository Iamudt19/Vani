"""Specialty-first symptom matching, humanized replies, and safe session memory.

Matches caller symptoms against the LIVE ``doctors`` table by specialty name
(never hardcoded doctor IDs like D01..D15), so answers stay accurate across
SQLite and MongoDB deployments. Keeps only non-PII conversational context
(last mentioned symptom, matched doctor, preferred day/time) for 15 minutes.
"""
from __future__ import annotations

import re
import threading
import time

DAYS = 'Monday Tuesday Wednesday Thursday Friday Saturday Sunday'.split()
CONTEXT_TTL = 900  # 15 minutes
_LOCK = threading.Lock()
_CONTEXT: dict[str, dict] = {}
_MAX_CONTEXTS = 1024

# Each entry: (canonical specialty substring, friendly label, symptom/alias regex)
# Order matters: more specific specialties come before General Physician.
SPECIALTY_RULES: tuple[tuple[str, str, str], ...] = (
    ('cardio', 'heart or chest discomfort',
     r'\b(?:heart|cardio\w*|palpitations?|rapid heartbeat|high pulse)\b|दिल|हृदय'),
    ('gastro', 'stomach pain',
     r'\b(?:stomach|abdomen|abdominal|tummy|belly|gastric|gastritis|acidity|acid reflux|'
     r'heartburn|indigestion|bloat\w*|gas pain|ulcer|loose motions?|diarrh?oea|'
     r'constipation|nausea|vomit\w*|food poisoning|jaundice|liver pain|pet\s+(?:me(?:in)?\s+)?dard|'
     r'pait\s+dard|gastroenterolog\w*)\b|पेट(?:\s*में)?\s*दर्द|उल्टी|दस्त|एसिडिटी|गैस'),
    ('ortho', 'leg, joint, or bone pain',
     r'\b(?:ortho\w*|bones?|legs?|knees?|joints?|back\s*(?:pain|ache)?|lower\s+back|upper\s+back|'
     r'waist|spine|ankles?|foots?|feet|heels?|toes?|thighs?|cal(?:f|ves)|shin|hips?|'
     r'shoulders?|arms?|elbows?|wrists?|hands?|fingers?|neck\s*(?:pain|stiff\w*)?|'
     r'fractures?|sprains?|twisted|arthritis|sciatica|slip\s*disc|muscle\s*(?:pain|pull|cramp)|'
     r'cramps?|pair\s+(?:me(?:in)?\s+)?dard|ghutn[ae]|kamar\s*dard|jod(?:o|on)?\s*(?:ka\s+)?dard|'
     r'haddi|swollen\s+(?:leg|knee|ankle|foot|joint))\b|पैर(?:\s*में)?\s*दर्द|घुटने|कमर\s*दर्द|जोड़ों|हड्डी'),
    ('neuro', 'headache or nerve symptoms',
     r'\b(?:neuro\w*|brain|headaches?|migraines?|head\s+pain|dizz(?:y|iness)|vertigo|'
     r'numb\w*|tingling|tremors?|nerves?|paralys\w*|memory\s+loss|sar\s*dard|sir\s*dard|'
     r'chakkar)\b|सिर\s*दर्द|चक्कर|सुन्न'),
    ('derma', 'skin or rash concern',
     r'\b(?:derma\w*|skin|rash\w*|itch\w*|pimples?|acne|eczema|fungal|hives|'
     r'hair\s*fall|dandruff|khujli|daane)\b|त्वचा|खुजली'),
    ('ophthalm', 'eye concern',
     r'\b(?:ophthalm\w*|eyes?|vision|blurr(?:y|ed)|cataract|conjunctivitis|'
     r'watery\s+eyes?|red\s+eye|aankh\w*)\b|आँख|आंख'),
    ('ent', 'ear, nose, or throat concern',
     r'\b(?:ent|ears?|earache|nose|sinus|tonsils?|hearing|blocked\s+nose|'
     r'throat\s*(?:pain|infection|ache)|sore\s+throat|kaan\s*dard|gala\s*dard)\b|कान(?:\s*में)?\s*दर्द|गले(?:\s*में)?\s*दर्द|नाक'),
    ('dent', 'dental or tooth pain',
     r'\b(?:dent\w*|tooth\w*|teeth|gums?|cavity|jaw\s*pain|wisdom\s+tooth|daant|dant)\b|दांत|दाँत'),
    ('pulmo', 'breathing or lung concern',
     r'\b(?:pulmo\w*|lungs?|asthma|wheez\w*|phlegm|pneumonia|bronchitis|'
     r'chest\s+congestion|persistent\s+cough)\b|फेफड़े|दमा'),
    ('endocrin', 'thyroid, diabetes, or hormone concern',
     r'\b(?:endocrin\w*|diabetes|diabetic|thyroid|insulin|hormon\w*|sugar\s+(?:problem|issue|high|low))\b|मधुमेह|थायराइड'),
    ('urol', 'urinary or bladder concern',
     r'\b(?:urolog\w*|urin\w*|bladder|prostate|kidney\s+stones?|uti|burning\s+(?:pee|urin\w*))\b|पेशाब'),
    ('nephr', 'kidney concern',
     r'\b(?:nephrolog\w*|kidneys?|renal|dialysis)\b|किडनी|गुर्दे'),
    ('gyn', "women's health concern",
     r'\b(?:gyn[ae]\w*|periods?|menstru\w*|pregnan\w*|maternity|pelvic\s+pain|pcos|pcod|ovar\w*)\b|गर्भावस्था|पीरियड'),
    ('pediatr', "child's health concern",
     r'\b(?:p[ae]diatr\w*|child(?:ren)?|bab(?:y|ies)|infants?|toddlers?|newborn|kids?|bachch?[ae])\b|बच्च[ाे]'),
    ('general', 'general health concern',
     r'\b(?:physician|general\s+doctor|fever|fevers|colds?|coughs?|flu|viral|chills?|'
     r'body\s*(?:pain|ache)|fatigue|weakness|tired\w*|dehydrat\w*|blood\s+pressure|'
     r'high\s+bp|low\s+bp|unwell|sick|not\s+feeling\s+well|general\s+checkup|'
     r'bukhar|khansi|zukam|kamzori|pain|ache|hurts?|hurting)\b|बुखार|खांसी|जुकाम|कमजोरी|दर्द'),
)

# Phrases that mention test/service names, not doctor symptom queries.
_LAB_PHRASE_RE = re.compile(
    r'\b(?:kidney\s+function|liver\s+function|blood\s+sugar|sugar\s+test|thyroid\s+(?:test|panel|profile)|'
    r'blood\s+test|urine\s+test|dengue\s+test|malaria\s+test|vitamin\s+(?:d|b12))\b',
    re.I,
)

# Wake words, voice-assistant misfires, and ambient filler.
_AMBIENT_RE = re.compile(
    r'^(?:(?:ok(?:ay)?|hey|hi|hello)\s+(?:google|siri|alexa|cortana|bixby|assistant)|'
    r'alexa|siri|cortana|testing|test\s*(?:1\s*2\s*3|mic|audio)?|mic\s*check|'
    r'uh+|um+|hmm+|huh+|ah+|oh+|err+|beep|thank\s*you|thanks|bye|goodbye)$',
    re.I,
)

_SYMPTOM_SIGNAL_RE = re.compile(
    r'\b(?:i\s*(?:am|\'m|have|got|feel|am\s+having|have\s+been\s+having)|having|suffering\s+from|'
    r'pain|ache|hurts?|hurting|swelling|swollen|fever|cough|cold|vomit\w*|nausea|diarrh?oea|'
    r'loose\s+motion|acidity|gas|headache|migraine|dizz\w*|rash\w*|itch\w*|sprain|fracture|'
    r'toothache|earache|sore\s+throat|bleeding|infection|burn\w*|cramp\w*|stiff\w*|dard|bukhar|'
    r'khansi|zukam|chakkar|ulti|dast|khujli)\b|दर्द|बुखार|खांसी|जुकाम|चक्कर|उल्टी|दस्त|खुजली',
    re.I,
)

# Specific human-friendly labels for common phrasing so replies echo what the caller said.
_PHRASE_LABELS: tuple[tuple[str, str], ...] = (
    (r'\bleg\s+pain|pain\s+in\s+(?:my\s+)?leg|leg\s+hurts?|pair\s+(?:me(?:in)?\s+)?dard', 'leg pain'),
    (r'\bknee\s+pain|pain\s+in\s+(?:my\s+)?knee|ghutn', 'knee pain'),
    (r'\bback\s+pain|lower\s+back|kamar\s*dard', 'back pain'),
    (r'\bneck\s+pain', 'neck pain'),
    (r'\bshoulder\s+pain', 'shoulder pain'),
    (r'\barm\s+pain|hand\s+pain|wrist\s+pain', 'arm or hand pain'),
    (r'\bjoint\s+pain|jod(?:o|on)?\s+dard', 'joint pain'),
    (r'\bankle|foot\s+pain|heel\s+pain', 'foot or ankle pain'),
    (r'\bstomach\s*(?:pain|ache)|abdominal\s+pain|tummy\s*(?:pain|ache)|belly\s*(?:pain|ache)|pet\s+(?:me(?:in)?\s+)?dard', 'stomach pain'),
    (r'\bacidity|acid\s+reflux|heartburn|indigestion|gastric|gastritis', 'acidity or gastric discomfort'),
    (r'\bloose\s+motion|diarrh?oea', 'loose motions'),
    (r'\bvomit\w*|nausea', 'nausea or vomiting'),
    (r'\bheadache|head\s+pain|migraine|sir\s*dard|sar\s*dard', 'a headache'),
    (r'\bdizz(?:y|iness)|vertigo|chakkar', 'dizziness'),
    (r'\btooth(?:ache| pain)|teeth\s+pain|gum\s+pain', 'tooth or gum pain'),
    (r'\bear(?:ache| pain)|pain\s+in\s+(?:my\s+)?ear', 'ear pain'),
    (r'\bsore\s+throat|throat\s+pain', 'a sore throat'),
    (r'\bfever|bukhar', 'a fever'),
    (r'\bcold\b|zukam', 'a cold'),
    (r'\bcough\b|khansi', 'a cough'),
    (r'\bbody\s*(?:pain|ache)', 'body pain'),
    (r'\bskin|rash\w*|itch\w*|khujli', 'a skin concern'),
    (r'\beye\s*(?:pain|problem|red|infection)|vision|blurr', 'an eye concern'),
)


def _sweep(now: float) -> None:
    expired = [k for k, v in _CONTEXT.items() if v.get('expires', 0) <= now]
    for k in expired:
        _CONTEXT.pop(k, None)
    if len(_CONTEXT) > _MAX_CONTEXTS:
        oldest = sorted(_CONTEXT.items(), key=lambda item: item[1].get('expires', 0))
        for k, _ in oldest[:len(_CONTEXT) - _MAX_CONTEXTS]:
            _CONTEXT.pop(k, None)


def get_context(sid: str | None) -> dict:
    if not sid:
        return {}
    with _LOCK:
        _sweep(time.monotonic())
        return dict(_CONTEXT.get(sid) or {})


def update_context(sid: str | None, **fields) -> None:
    if not sid:
        return
    now = time.monotonic()
    with _LOCK:
        _sweep(now)
        cur = _CONTEXT.setdefault(sid, {})
        for k, v in fields.items():
            if v is not None:
                cur[k] = v
        cur['expires'] = now + CONTEXT_TTL


def clear_context(sid: str | None) -> None:
    if not sid:
        return
    with _LOCK:
        _CONTEXT.pop(sid, None)


def is_ambient(text: str) -> bool:
    clean = re.sub(r'[.,!?₹।]+', '', (text or '').strip()).strip()
    if not clean:
        return False
    return bool(_AMBIENT_RE.fullmatch(clean))


def is_symptom_statement(text: str) -> bool:
    q = (text or '').lower().strip()
    if not q or _LAB_PHRASE_RE.search(q):
        return False
    if re.search(r'\b(cost|price|fee|charge|how much|rate|hours|timing|department)\b', q):
        return False
    if re.search(r'\b(book|reserve|schedule|cancel|reschedule|open\s+(?:an?\s+)?appointment)\b', q):
        return False
    return bool(_SYMPTOM_SIGNAL_RE.search(q))


def _symptom_label(q: str, default: str) -> str:
    for pattern, label in _PHRASE_LABELS:
        if re.search(pattern, q, re.I):
            return label
    return default


def identify_specialty(q: str) -> tuple[str, str] | None:
    """Return ``(specialty_key, human_label)`` or ``None``."""
    low = (q or '').lower()
    if _LAB_PHRASE_RE.search(low):
        return None
    for spec_key, default_label, pattern in SPECIALTY_RULES:
        if re.search(pattern, low, re.I):
            return spec_key, _symptom_label(low, default_label)
    return None


def match_doctor(docs, q: str):
    """Match a doctor by name, exact specialty, or specialty-keyed symptoms."""
    low = (q or '').lower()
    # 1. Explicit doctor surname match (e.g., "Dr. Sharma", "Sharma's fee")
    doc = next((d for d in docs if re.search(r"\b" + re.escape(d[1].lower()) + r"(?:'s|s)?\b", low)), None)
    if doc:
        return doc
    if _LAB_PHRASE_RE.search(low):
        return None
    # 2. Exact specialty match against live DB specialty strings
    doc = next((d for d in docs if d[2].lower() in low), None)
    if doc:
        return doc
    # 3. Specialty-keyed symptom / alias match against live DB rows
    found = identify_specialty(low)
    if found:
        spec_key, _ = found
        doc = next((d for d in docs if spec_key in d[2].lower()), None)
        if doc:
            return doc
    return None


def doctors_for_specialty(docs, spec_key: str):
    return [d for d in docs if spec_key in d[2].lower()]


def _format_days(indices: str) -> str:
    names = [DAYS[int(i)] for i in indices if i.isdigit() and 0 <= int(i) < 7]
    if not names:
        return ''
    if len(names) == 1:
        return names[0]
    if len(names) == 6 and names[0] == 'Monday' and names[-1] == 'Saturday':
        return 'Monday to Saturday'
    return ', '.join(names[:-1]) + ', and ' + names[-1]


def _clock(h: int) -> str:
    return f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}"


def _format_doctor(doc) -> str:
    _, name, spec, weekdays, start, end, fee = doc
    day_str = _format_days(str(weekdays))
    hours = f"{_clock(int(start))} to {_clock(int(end))}"
    return f"Dr. {name} ({spec}) is available {day_str} from {hours} (consultation fee: {fee} rupees)"


def parse_flexible_hour(text: str) -> float | None:
    """Parse spoken times including 12h, 24h, and filler words like 'at like 14'."""
    low = (text or '').lower()
    m = re.search(r'\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(a\.?m\.?|p\.?m\.?|in the morning|in the afternoon|in the evening)\b', low)
    if m:
        hh = int(m[1]) % 12
        mm = int(m[2] or 0)
        suffix = m[3].replace('.', '')
        if suffix in ('pm', 'in the afternoon', 'in the evening'):
            hh += 12
        return hh + mm / 60.0
    m = re.search(r'\b([01]?\d|2[0-3]):([0-5]\d)\b', low)
    if m:
        return int(m[1]) + int(m[2]) / 60.0
    m = re.search(r'\b(?:at|around|about|by)\s+(?:like\s+|maybe\s+|around\s+)?([01]?\d|2[0-3])\b', low)
    if m:
        hh = int(m[1])
        if 1 <= hh <= 7:
            hh += 12
        return float(hh)
    return None


def _format_hour(h: float) -> str:
    hh = int(h)
    mm = round((h - hh) * 60)
    ampm = 'AM' if hh < 12 else 'PM'
    h12 = hh % 12 or 12
    return f'{h12}:{mm:02d} {ampm}' if mm else f'{h12} {ampm}'


def _doctor_works_at(doc, weekday: int | None, hour: float | None) -> bool:
    _, _, _, weekdays, start, end, _ = doc
    if weekday is not None and str(weekday) not in str(weekdays):
        return False
    if hour is not None and not (int(start) <= hour < int(end)):
        return False
    return True


def _format_doctor_short(doc) -> str:
    _, name, spec, weekdays, start, end, fee = doc
    day_str = _format_days(str(weekdays))
    hours = f"{_clock(int(start))} to {_clock(int(end))}"
    return f"Dr. {name} ({spec}), available {day_str} from {hours} for {fee} rupees"


def symptom_reply(sid: str | None, docs, question: str, lang: str = 'en', *, extra_hint: str = '') -> dict | None:
    """Build an empathetic, DB-grounded reply suggesting ONE doctor at a time."""
    found = identify_specialty(question)
    if not found and not is_symptom_statement(question):
        return None
    spec_key, label = found if found else ('general', _symptom_label(question.lower(), 'your symptoms'))
    matches = doctors_for_specialty(docs, spec_key)
    fallback_gp = False
    if not matches and spec_key != 'general':
        matches = doctors_for_specialty(docs, 'general')
        fallback_gp = bool(matches)

    ctx = get_context(sid)
    repeated = bool(ctx.get('symptom_label') == label and time.monotonic() - ctx.get('last_symptom_at', 0) < 180)
    chosen = matches[0] if matches else None

    if sid:
        update_context(
            sid,
            symptom_label=label,
            specialty_key=spec_key if not fallback_gp else 'general',
            specialty=chosen[2] if chosen else spec_key,
            doctor_id=chosen[0] if chosen else None,
            doctor_name=chosen[1] if chosen else None,
            rejected_ids=[],
            preferred_day=None,
            preferred_hour=None,
            last_symptom_at=time.monotonic(),
            repeat_count=(ctx.get('repeat_count', 0) + 1) if repeated else 1,
        )

    has_more = len(matches) > 1
    if lang in ('hi', 'hinglish'):
        if chosen:
            _, name, spec, weekdays, start, end, fee = chosen
            day_str = _format_days(str(weekdays))
            hours = f"{_clock(int(start))} से {_clock(int(end))}"
            alt_q = 'या कोई दूसरा डॉक्टर/दिन देखना चाहेंगे?' if has_more else 'या कोई दूसरा दिन?'
            if repeated:
                text = (
                    f"जी, मैं समझ रही हूँ कि आपको {label} की परेशानी हो रही है। "
                    f"डॉक्टर {name} ({spec}) {day_str}, {hours} उपलब्ध हैं, शुल्क {fee} रुपये है। "
                    f"क्या आप उनके साथ अपॉइंटमेंट बुक करना चाहेंगे, {alt_q}"
                )
            elif fallback_gp:
                text = (
                    f"आपकी परेशानी सुनकर खेद है। अभी इसका अलग विशेषज्ञ नहीं है, "
                    f"लेकिन डॉक्टर {name} ({spec}) {day_str}, {hours} उपलब्ध हैं (शुल्क {fee} रुपये)। "
                    f"मैं निदान नहीं कर सकती — क्या मैं उनके साथ बुक करूँ, {alt_q}"
                )
            else:
                text = (
                    f"आपकी परेशानी सुनकर खेद है। मैं निदान नहीं कर सकती, लेकिन इसके लिए "
                    f"डॉक्टर {name} ({spec}) {day_str}, {hours} उपलब्ध हैं (शुल्क {fee} रुपये)। "
                    f"क्या आप इनके साथ अपॉइंटमेंट बुक करना चाहेंगे, {alt_q}"
                )
        else:
            text = (
                "आपकी परेशानी सुनकर खेद है। मैं बीमारी का निदान नहीं कर सकती, "
                "और अभी सही डॉक्टर का विवरण उपलब्ध नहीं है। कृपया रिसेप्शन से संपर्क करें ताकि वे तुरंत मदद कर सकें।"
            )
        if extra_hint:
            text += ' ' + extra_hint
        return {
            'reply': text, 'topic': 'doctors', 'source': 'CarePlus',
            'detectedLang': lang, 'suggestedDoctor': chosen[0] if chosen else None,
            'localized': True,
        }

    # English humanized response — always ONE doctor at a time
    if chosen:
        doc_line = _format_doctor_short(chosen)
        alt_hint = ', or would you prefer another doctor or day?' if has_more else ', or would you prefer a different day?'
        if repeated:
            text = (
                f"I'm still here with you — I understand you're dealing with {label}. "
                f"{doc_line}. "
                f"If the pain is severe or sudden, please seek urgent medical care right away. "
                f"Are you okay with Dr. {chosen[1]}{alt_hint}"
            )
        elif fallback_gp:
            text = (
                f"I'm sorry you're dealing with {label}. I can't diagnose symptoms, "
                f"and we don't list a dedicated specialist for that right now. "
                f"A good first step is {doc_line}. "
                f"Are you okay booking with Dr. {chosen[1]}{alt_hint}"
            )
        else:
            text = (
                f"I'm sorry to hear you're dealing with {label}. I can't diagnose symptoms, "
                f"but {doc_line}. "
                f"Are you okay with Dr. {chosen[1]}{alt_hint}"
            )
    else:
        text = (
            f"I'm sorry you're dealing with {label}. I can't diagnose symptoms, "
            "and I don't see an open specialist listed right now. "
            "Please contact reception and our team will gladly help you see the right doctor."
        )
    if extra_hint:
        text += ' ' + extra_hint
    return {
        'reply': text, 'topic': 'doctors', 'source': 'CarePlus',
        'detectedLang': lang, 'suggestedDoctor': chosen[0] if chosen else None,
        'localized': True,
    }


def next_doctor_reply(sid: str | None, docs, question: str, lang: str = 'en') -> dict | None:
    """Offer the next available doctor in the remembered specialty when caller declines."""
    ctx = get_context(sid)
    spec_key = ctx.get('specialty_key')
    if not spec_key:
        return None
    rejected = list(ctx.get('rejected_ids') or [])
    if ctx.get('doctor_id') and ctx['doctor_id'] not in rejected:
        rejected.append(ctx['doctor_id'])
    candidates = [d for d in doctors_for_specialty(docs, spec_key) if d[0] not in rejected]
    label = ctx.get('symptom_label') or 'your visit'
    if not candidates:
        if sid:
            update_context(sid, rejected_ids=[], last_symptom_at=time.monotonic())
        msg = (
            f"Dr. {ctx.get('doctor_name', 'that doctor')} is the only {ctx.get('specialty', 'matching')} specialist I see right now for {label}. "
            "Would you like to try a different day with them, or should I connect you with reception?"
            if lang == 'en' else
            "अभी यही एक विशेषज्ञ उपलब्ध हैं। क्या आप दूसरा दिन देखना चाहेंगे या रिसेप्शन से बात करें?"
        )
        return {'reply': msg, 'topic': 'doctors', 'source': 'CarePlus', 'detectedLang': lang, 'localized': True}
    chosen = candidates[0]
    if sid:
        update_context(
            sid,
            doctor_id=chosen[0],
            doctor_name=chosen[1],
            specialty=chosen[2],
            rejected_ids=rejected,
            last_symptom_at=time.monotonic(),
        )
    has_more = len(candidates) > 1
    alt = ', or would you prefer another doctor or day?' if has_more else ', or would you prefer another day?'
    if lang in ('hi', 'hinglish'):
        msg = f"कोई बात नहीं। {_format_doctor_short(chosen)}। क्या आप डॉक्टर {chosen[1]} के साथ बुक करना चाहेंगे?"
    else:
        msg = f"No problem. How about {_format_doctor_short(chosen)}? Are you okay with Dr. {chosen[1]}{alt}"
    return {
        'reply': msg, 'topic': 'doctors', 'source': 'CarePlus',
        'detectedLang': lang, 'suggestedDoctor': chosen[0], 'localized': True,
    }


def match_slot_reply(sid: str | None, docs, question: str, day_date, hour_val: float | None, lang: str = 'en') -> dict | None:
    """When caller replies with a day/time after a symptom suggestion, match ONE doctor who actually works then."""
    ctx = get_context(sid)
    spec_key = ctx.get('specialty_key')
    if not spec_key or not ctx.get('doctor_id'):
        return None
    matches = doctors_for_specialty(docs, spec_key)
    if not matches:
        return None
    current_doc = next((d for d in matches if d[0] == ctx['doctor_id']), matches[0])
    weekday = day_date.weekday() if day_date else None
    day_name = day_date.strftime('%A') if day_date else None
    when_bits = []
    if day_name:
        when_bits.append(f'on {day_name}')
    if hour_val is not None:
        when_bits.append(f'at {_format_hour(hour_val)}')
    when_text = ' '.join(when_bits) or 'at that time'

    if _doctor_works_at(current_doc, weekday, hour_val):
        chosen = current_doc
        switched = False
    else:
        others = [d for d in matches if d[0] != current_doc[0] and _doctor_works_at(d, weekday, hour_val)]
        if others:
            chosen = others[0]
            switched = True
        else:
            day_str = _format_days(str(current_doc[3]))
            hours = f"{_clock(int(current_doc[4]))} to {_clock(int(current_doc[5]))}"
            if sid:
                update_context(sid, preferred_day=str(day_date) if day_date else None,
                               preferred_hour=hour_val, last_symptom_at=time.monotonic())
            msg = (
                f"None of our {current_doc[2]} doctors are scheduled {when_text}. "
                f"Dr. {current_doc[1]} is available {day_str} from {hours} for {current_doc[6]} rupees. "
                "Would you like to pick one of those days, or try a different time?"
            )
            return {
                'reply': msg, 'topic': 'doctors', 'source': 'CarePlus',
                'detectedLang': lang, 'suggestedDoctor': current_doc[0], 'localized': True,
            }

    if sid:
        update_context(
            sid,
            doctor_id=chosen[0],
            doctor_name=chosen[1],
            specialty=chosen[2],
            preferred_day=str(day_date) if day_date else None,
            preferred_hour=hour_val,
            last_symptom_at=time.monotonic(),
        )
    if switched:
        msg = (
            f"Dr. {current_doc[1]} isn't available {when_text}, but Dr. {chosen[1]} ({chosen[2]}) is available {when_text} "
            f"(consultation fee: {chosen[6]} rupees). Are you okay with Dr. {chosen[1]}, or would you like another day?"
        )
    else:
        msg = (
            f"Yes, Dr. {chosen[1]} ({chosen[2]}) is available {when_text} for {chosen[6]} rupees. "
            f"Would you like me to book that slot with Dr. {chosen[1]}?"
        )
    return {
        'reply': msg, 'topic': 'doctors', 'source': 'CarePlus',
        'detectedLang': lang, 'suggestedDoctor': chosen[0], 'localized': True,
    }


def is_mid_call_greeting(text: str) -> bool:
    clean = re.sub(r'[.,!?।]+', '', (text or '').lower()).strip()
    return bool(re.fullmatch(r'(?:ok(?:ay)?\s+|yeah\s+|uh\s+|um\s+)?(?:hello+|hi+|hey+|namaste|listening|are you there)', clean))


def resume_prompt(sid: str | None, lang: str = 'en') -> dict | None:
    """Continue naturally where the conversation left off instead of replaying the welcome menu."""
    ctx = get_context(sid)
    if not ctx.get('doctor_name'):
        return None
    doc_name = ctx['doctor_name']
    label = ctx.get('symptom_label') or 'your visit'
    when_bits = []
    if ctx.get('preferred_day'):
        when_bits.append(f"on {ctx['preferred_day']}")
    if ctx.get('preferred_hour') is not None:
        when_bits.append(f"at {_format_hour(ctx['preferred_hour'])}")
    when_str = (' ' + ' '.join(when_bits)) if when_bits else ''
    if lang in ('hi', 'hinglish'):
        msg = f"जी, मैं सुन रही हूँ। हम {label} के लिए डॉक्टर {doc_name}{when_str} की बात कर रहे थे। क्या आप उनके साथ अपॉइंटमेंट बुक करना चाहेंगे या कोई दूसरा डॉक्टर/दिन देखें?"
    else:
        msg = f"Yes, I'm here! We were looking at Dr. {doc_name}{when_str} for {label}. Are you okay booking with Dr. {doc_name}, or would you like another doctor or day?"
    return {'reply': msg, 'topic': 'doctors', 'source': 'CarePlus', 'detectedLang': lang, 'localized': True}


def ambient_reply(lang: str = 'en') -> dict:
    if lang in ('hi', 'hinglish'):
        text = (
            "जी, मैं वानी हूँ, केयरप्लस हॉस्पिटल की असिस्टेंट। मुझे आपका सवाल ठीक से नहीं मिला — "
            "क्या आप किसी डॉक्टर, अस्पताल के समय, या अपॉइंटमेंट के बारे में पूछना चाहते हैं?"
        )
    else:
        text = (
            "I'm Vani, CarePlus Hospital's assistant. I didn't catch a hospital request there — "
            "are you looking for a doctor, hospital timings, or would you like to book an appointment?"
        )
    return {'reply': text, 'topic': 'hospital', 'source': 'CarePlus', 'detectedLang': lang, 'localized': True}


def emergency_reply(lang: str = 'en') -> str:
    if lang in ('hi', 'hinglish'):
        return (
            "यह गंभीर आपात स्थिति हो सकती है — कृपया तुरंत 108 या स्थानीय आपातकालीन सेवा को कॉल करें, "
            "या केयरप्लस के 24 घंटे खुले इमरजेंसी विभाग में जाएँ। मैं निदान या आपातकालीन उपचार नहीं कर सकती।"
        )
    return (
        "This sounds like a possible emergency. Please call 108 or your local emergency services immediately, "
        "or go to CarePlus Hospital's 24-hour Emergency desk right away. "
        "I can't diagnose, provide emergency treatment, or dispatch help."
    )
