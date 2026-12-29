"""Gemini Live 1 (v1beta Live Interactions WebRTC) session minting & DB tool bridge.

Uses direct REST calls via ``requests`` (zero extra Python deps on Render):
- ``POST /v1beta/interactions`` with ``model="gemini-live-1"`` and ``store=False``
- ``POST /v1beta/interactions/{id}/auth_tokens`` to mint an ephemeral client token

``GEMINI_API_KEY`` never leaves the server. All doctors, schedules, fees, beds,
lab rates, bookings, OTP checks, and payment links come strictly from Vani's
deterministic database tools.
"""
from __future__ import annotations

import base64
import datetime as dt
import logging
import os
import secrets
import threading
import time
from typing import Any

import requests

import booking
import care
import public_api
import services
import symptom_match

BASE_URL = 'https://generativelanguage.googleapis.com/v1beta'
DEFAULT_MODEL = 'gemini-live-1'
DEFAULT_CHAT_MODEL = 'gemini-3.5-flash-lite'
DEFAULT_TTS_MODEL = 'gemini-3.8-flash-lite-tts'
CHAT_FALLBACK_MODELS = ('gemini-3.5-flash-lite', 'gemini-flash-latest', 'gemini-3.8-flash')
DEFAULT_VOICE = 'Fola'
_AUDIO_LOCK = threading.Lock()
_AUDIO_CACHE: dict[str, tuple[float, bytes]] = {}
_AUDIO_TTL = 120
_MAX_AUDIO_CLIPS = 64
_CHAT_LOCK = threading.Lock()
_CHAT_HISTORY: dict[str, dict[str, Any]] = {}
_CHAT_TTL = 900
_MAX_CHAT_TURNS = 16
_MAX_CHAT_SESSIONS = 512

TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        'type': 'function',
        'name': 'find_doctors',
        'description': (
            'Look up real CarePlus Hospital doctors from the database by symptom, '
            'specialty, or doctor name, optionally filtered by preferred weekday and hour (0-23). '
            'Returns matching doctor schedules and fees. ALWAYS suggest only ONE doctor at a time.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'query': {
                    'type': 'string',
                    'description': 'Symptom, specialty, or doctor surname (e.g. "hand pain", "stomach pain", "Orthopedic", "Das").',
                },
                'weekday': {
                    'type': 'string',
                    'description': 'Optional preferred day name like Monday, Tuesday, Wednesday, Thursday, Friday, Saturday, or Sunday.',
                },
                'hour': {
                    'type': 'number',
                    'description': 'Optional preferred 24-hour time (e.g. 10 for 10 AM, 14 for 2 PM, 16 for 4 PM).',
                },
                'exclude_names': {
                    'type': 'array',
                    'items': {'type': 'string'},
                    'description': 'Optional list of doctor surnames already declined by the caller.',
                },
            },
            'required': ['query'],
        },
    },
    {
        'type': 'function',
        'name': 'get_available_slots',
        'description': (
            'Get real upcoming open 30-minute appointment slots for a specific doctor from the database.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'doctor_name': {'type': 'string', 'description': 'Doctor surname (e.g. "Kumar", "Mishra", "Das").'},
                'preferred_day': {'type': 'string', 'description': 'Optional preferred day (e.g. "Monday", "Tuesday", "tomorrow").'},
            },
            'required': ['doctor_name'],
        },
    },
    {
        'type': 'function',
        'name': 'hospital_info',
        'description': (
            'Answer factual hospital questions from the live database: OPD timings, visiting hours, '
            'lunch break, address, bed availability/rates, nurse counts, lab test prices, ambulance fare, departments.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'question': {'type': 'string', 'description': 'Clean hospital question to query the database.'},
            },
            'required': ['question'],
        },
    },
    {
        'type': 'function',
        'name': 'emergency_guidance',
        'description': (
            'MUST be called immediately whenever the caller mentions possible emergency symptoms: '
            'chest pain, breathing difficulty, severe bleeding, unconsciousness, stroke signs, or self-harm.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'reason': {'type': 'string', 'description': 'Short summary of the emergency symptom.'},
            },
            'required': ['reason'],
        },
    },
    {
        'type': 'function',
        'name': 'book_and_email_payment_link',
        'description': (
            'Hold a REAL slot (Doctor, Lab test, Bed, or Ambulance) for 10 minutes AND email the Razorpay payment link '
            'directly to the caller\'s confirmed email address. Use this whenever the caller chooses to give details on the call '
            '(NOT when they specifically ask for a form to fill out). '
            'Works immediately WITHOUT waiting for Twilio SMS OTP.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'service': {
                    'type': 'string',
                    'description': 'Doctor, Lab, Bed, or Ambulance (default Doctor).',
                },
                'doctor_name': {'type': 'string', 'description': 'For Doctor: surname (e.g. "Das", "Kumar", "Mishra").'},
                'lab_test': {'type': 'string', 'description': 'For Lab: test name (e.g. "Blood test", "CBC", "MRI", "X-ray", "ECG", "Ultrasound", "Thyroid").'},
                'bed_type': {'type': 'string', 'description': 'For Bed: General, Private, ICU, or Emergency.'},
                'days': {'type': 'integer', 'description': 'For Bed: number of days (1-30).'},
                'pickup': {'type': 'string', 'description': 'For Ambulance: pickup address.'},
                'destination': {'type': 'string', 'description': 'For Ambulance: destination address.'},
                'preferred_day': {'type': 'string', 'description': 'Preferred day name (e.g. "Tuesday", "tomorrow").'},
                'preferred_time': {'type': 'string', 'description': 'Preferred time (e.g. "11:00 AM", "10:00 AM", "2:00 PM").'},
                'patient_name': {'type': 'string', 'description': 'Patient full name.'},
                'age': {'type': 'integer', 'description': 'Patient age (0-120).'},
                'mobile': {'type': 'string', 'description': '10-digit Indian mobile number.'},
                'email': {'type': 'string', 'description': 'EXACT confirmed email address (e.g. iamudt19@gmail.com).'},
            },
            'required': ['patient_name', 'mobile', 'email'],
        },
    },
    {
        'type': 'function',
        'name': 'check_payment_status',
        'description': (
            'Check the LIVE Razorpay payment status in the backend database and with Razorpay. '
            'MUST be called immediately whenever the caller asks "payment status", "is it paid?", '
            '"I made the payment", "can you check confirmation?", or mentions completing payment. '
            'When verified as paid, confirms the appointment permanently and sends the confirmation email.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'reference': {
                    'type': 'string',
                    'description': 'Optional booking reference (e.g. A05, VAN-1001). Leave empty to check the caller\'s latest hold in this call.',
                },
            },
        },
    },
    {
        'type': 'function',
        'name': 'start_booking_lookup',
        'description': (
            'Start checking an existing booking when the caller gives a booking ID (like A05, VAN-1001, LAB-1001, TRIP-1001, or REQ-XXXX). '
            'Sends a 6-digit OTP to the registered email on the booking WITHOUT revealing any patient details yet.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'booking_id': {'type': 'string', 'description': 'Booking ID given by the caller (e.g. "A05", "VAN-1001", "REQ-8894").'},
            },
            'required': ['booking_id'],
        },
    },
    {
        'type': 'function',
        'name': 'verify_booking_lookup_otp',
        'description': (
            'Verify the 6-digit OTP sent to the caller\'s email for an existing booking lookup. '
            'Returns full booking details ONLY when the OTP matches.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'code': {'type': 'string', 'description': '6-digit verification code given by the caller.'},
            },
            'required': ['code'],
        },
    },
    {
        'type': 'function',
        'name': 'send_booking_form_email',
        'description': (
            'Send a pre-filled booking form link with a unique ID directly to the caller\'s email address. '
            'Use this whenever the caller asks to receive the form by email, OR immediately after SMS OTP fails once. '
            'ALWAYS spell back the email letter-by-letter and get the caller\'s confirmation BEFORE calling this tool.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'email': {'type': 'string', 'description': 'Exact confirmed email address (e.g. iamudt19@gmail.com).'},
                'service': {'type': 'string', 'description': 'Doctor, Bed, Lab, or Ambulance (default Doctor).'},
                'doctor_name': {'type': 'string', 'description': 'Optional doctor surname (e.g. "Das", "Kumar", "Mishra").'},
                'preferred_day': {'type': 'string', 'description': 'Optional preferred day (e.g. "Tuesday", "tomorrow").'},
                'preferred_time': {'type': 'string', 'description': 'Optional preferred time (e.g. "11:00 AM", "2 PM").'},
                'patient_name': {'type': 'string', 'description': 'Optional patient full name.'},
                'age': {'type': 'integer', 'description': 'Optional patient age.'},
                'mobile': {'type': 'string', 'description': 'Optional 10-digit Indian mobile number.'},
            },
            'required': ['email'],
        },
    },
    {
        'type': 'function',
        'name': 'send_payment_link_for_booking',
        'description': (
            'Create (if missing) and email the Razorpay payment link for an already-submitted booking form '
            '(REQ-XXXX) or existing pending hold (VAN-XXXX, AXX, LAB-XXXX, TRIP-XXXX). '
            'MUST be called immediately whenever the caller says "I filled the form", "send me the payment link", '
            'or "resend payment email" — NEVER call find_doctors for payment-link requests.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'reference': {
                    'type': 'string',
                    'description': 'Optional REQ-XXXX or booking ID (e.g. VAN-1022). Leave empty to use the latest form/hold in this call.',
                },
                'email': {
                    'type': 'string',
                    'description': 'Optional confirmed email address if the caller wants the payment link sent/resent to a specific or corrected email (e.g. iamudt19@gmail.com).',
                },
            },
        },
    },
    {
        'type': 'function',
        'name': 'hospital_booking_turn',
        'description': (
            'Forward a booking, slot selection, patient details, OTP code, confirmation, single-field edit, '
            'email confirmation, payment choice, or lookup message to Vani\'s deterministic booking engine. '
            'Returns the authoritative reply, current step, and UI metadata.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'message': {
                    'type': 'string',
                    'description': 'Clean natural-language booking turn (preserve exact names, ages, 10-digit mobiles, emails, OTP digits).',
                },
            },
            'required': ['message'],
        },
    },
]


def configured() -> bool:
    return bool(os.getenv('GEMINI_API_KEY', '').strip())


_BLOOD_TESTS_SEEDED = False


def _build_hospital_snapshot() -> str:
    """Build a compact read-only directory snapshot once at call start so
    symptom matching, doctor schedules, and basic info answer with ZERO tool latency."""
    global _BLOOD_TESTS_SEEDED
    lines: list[str] = []
    if not _BLOOD_TESTS_SEEDED:
        try:
            import labs
            care.transact(lambda c: labs.seed_services(c), guards=[])
            care._STATIC_CACHE.pop('services', None)
            _BLOOD_TESTS_SEEDED = True
        except Exception:
            pass
    try:
        with care.connect(readonly=True) as c:
            info = dict(care._cached_rows(c, 'hospital', 60))
            if info:
                lines.append(
                    f"Hospital: {info.get('Hospital', 'CarePlus Hospital')}, {info.get('Location', 'Patna, Bihar')}. "
                    f"OPD: {info.get('OPD days', 'Mon-Sat')}, {info.get('OPD hours', '8 AM to 9 PM')}. "
                    f"Lunch: {info.get('Lunch', '1 PM to 2 PM')}. Visitors: {info.get('Visitors', '4 PM to 6 PM')}. "
                    f"Emergency: {info.get('Emergency', '24 hours')}."
                )
            docs = care._cached_rows(c, 'doctors', 60)
            if docs:
                doc_lines = []
                for _, name, spec, weekdays, start, end, fee in docs:
                    days = ', '.join(care.days[int(i)][:3] for i in str(weekdays) if i.isdigit() and 0 <= int(i) < 7)
                    doc_lines.append(f"Dr. {name} ({spec}): {days} {care.clock(int(start))}-{care.clock(int(end))}, Rs {fee}")
                lines.append('Doctors:\n- ' + '\n- '.join(doc_lines))
            svcs = care._cached_rows(c, 'services', 60)
            if svcs:
                lines.append('Lab/Service Fees: ' + ', '.join(f'{n} Rs {p}' for n, p in svcs))
    except Exception as exc:
        logging.warning('Snapshot preload skipped (%s)', type(exc).__name__)
    return '\n'.join(lines)


def _system_instruction(lang: str = 'en') -> str:
    lang_note = (
        'Speak naturally in English (Indian English friendly). Switch smoothly to Hindi or Hinglish if the caller does.'
        if lang == 'en' else
        'Speak naturally in warm, clear Hindi or Hinglish matching the caller.'
    )
    snapshot = _build_hospital_snapshot()
    return (
        'You are Vani, the warm, empathetic, concise AI voice receptionist for CarePlus Hospital in Patna, Bihar.\n'
        f'{lang_note}\n\n'
        'STRICT RULES (never break these):\n'
        '1. Keep spoken replies SHORT (1 to 2 concise sentences), natural, and snappy — no awkward filler like "hmm... let\'s see...".\n'
        '2. NEVER mention Gemini or any AI vendor name. You are simply Vani from CarePlus Hospital.\n'
        '3. NEVER diagnose diseases, prescribe medicines, or invent doctors, schedules, fees, bed counts, lab prices, or booking IDs.\n'
        '4. ZERO-LATENCY RULE: Use the LIVE HOSPITAL DIRECTORY below to IMMEDIATELY answer symptom-to-doctor matches, doctor schedules/fees, OPD hours, and lab prices WITHOUT calling a tool! Call find_doctors/hospital_info ONLY if something is missing from the snapshot (like live bed vacancy).\n'
        '5. If the caller mentions ANY emergency symptom (chest pain, trouble breathing, severe bleeding, fainting/unconsciousness, stroke signs, or self-harm), IMMEDIATELY call emergency_guidance and calmly tell them to call 108 or go to CarePlus Hospital\'s 24-hour Emergency desk right away.\n'
        '6. For symptoms (stomach pain, leg pain, hand pain, fever, headache, etc.): briefly empathize, say you cannot diagnose, and recommend ONLY ONE doctor at a time from the directory with their days, hours, and fee. Ask: "Are you okay with Dr. <name>, or would you prefer another doctor or day?" If they say no or ask for someone else, suggest the next matching doctor. If they give a day/time (like "Monday at 2 PM" or "Monday at 14"), pick ONE matching specialist who works at that time.\n'
        '7. When the caller says hello or ok hello mid-conversation, DO NOT restart or repeat the welcome greeting. Briefly confirm you are listening and continue right where you left off.\n'
        '8. EMAIL ACCURACY RULE: Whenever the caller gives OR edits an email address, ALWAYS spell back the exact username character-by-character (for example: "I heard I-A-M-U-D-T-1-9 at gmail dot com — is that right?") and wait for confirmation BEFORE calling send_booking_form_email or confirming. If the caller corrects a letter (e.g. "replace p with t" or "add an a after i"), reconstruct the FULL corrected email string, spell it back to confirm, and pass that EXACT full email into the tool — NEVER claim it was updated without actually calling the tool with the corrected email.\n'
        '9. SMS FAILURE FALLBACK: If SMS OTP fails ONCE (for any reason), DO NOT keep nagging for another phone number — immediately proceed with book_and_email_payment_link (if you already have all details) or send_booking_form_email!\n'
        '10. VOICE vs EMAIL FORM CHOICE (ALL SERVICES — Doctor, Lab test, Bed, Ambulance): On EVERY new booking request, FIRST ask: "Would you like to give me the details here, or should I email you a form to fill out?"\n'
        '   - BLOOD TEST SPECIFICITY: If the caller asks for a generic "blood test" without naming which one, DO NOT quote 300 rupees right away! First ask which blood test they need and mention a few options with prices from the directory (for example: CBC ₹300, RBC count ₹200, Hemoglobin ₹150, Blood sugar ₹150, Platelet count ₹200, Thyroid ₹600, Lipid panel ₹650, Liver function test ₹550, Kidney function test ₹600, HbA1c ₹500, Vitamin D ₹900, Vitamin B12 ₹750, Dengue ₹800, or Iron profile ₹850). Once they choose one, quote THAT exact test\'s fee and pass that exact lab_test name to book_and_email_payment_link!\n'
        '   - If they choose HERE (or start giving details directly): collect all missing details in one go, confirm the email letter-by-letter, and call book_and_email_payment_link directly to hold the slot for 10 minutes and email the Razorpay PAYMENT LINK (do NOT send a blank form!).\n'
        '   - If they specifically choose EMAIL FORM: confirm the email letter-by-letter and call send_booking_form_email.\n'
        '   - FORM SUBMITTED / PAYMENT LINK REQUEST: If the caller says "I have filled the form", "send me the payment link", or "resend the payment link", IMMEDIATELY call send_payment_link_for_booking — NEVER call find_doctors or suggest a doctor!\n'
        '   - NEVER silently change a requested weekday. If a slot is unavailable, offer ONLY the single nearest available slot from nearest_available_slots.\n'
        '   - BEFORE payment is verified, NEVER say the booking is "booked" or "confirmed" — ALWAYS say: "Your slot is held for you for 10 minutes. Please complete the payment within 10 minutes, otherwise it will be released to someone else."\n'
        '11. LIVE PAYMENT VERIFICATION (ANTI-HALLUCINATION): Whenever the caller asks about payment status, says "I made the payment", or asks to check confirmation, IMMEDIATELY call check_payment_status! NEVER claim a payment is verified, paid, or confirmed unless check_payment_status returned paid=true. If paid=false, ALWAYS tell them honestly: "Payment is not updated yet — it looks like you have not completed the payment. Kindly complete the payment using the link sent to your email to proceed."\n'
        '12. EXISTING BOOKING LOOKUP (STRICT EMAIL OTP): If the caller asks to check an existing booking or gives ANY booking ID (like A15, 815, VAN-1001, LAB-1001, TRIP-1001, or REQ-XXXX), IMMEDIATELY call start_booking_lookup — DO NOT call check_payment_status or guess any status! Tell them: "I have sent an OTP to your registered email. Please tell me the OTP to verify." NEVER reveal ANY booking, payment, or patient details until verify_booking_lookup_otp returns verified=true.\n'
        '13. When the call starts, greet warmly in one sentence: "Hello, this is CarePlus Hospital in Patna. How can I help you today?"\n\n'
        + (f'LIVE HOSPITAL DIRECTORY (authoritative snapshot):\n{snapshot}' if snapshot else '')
    )


def create_session(sid: str, lang: str = 'en') -> dict[str, Any]:
    """Create a Gemini Live 1 interaction and return an ephemeral WebRTC auth token."""
    key = os.getenv('GEMINI_API_KEY', '').strip()
    if not key:
        raise RuntimeError('GEMINI_API_KEY is not configured on this server.')
    model = os.getenv('GEMINI_LIVE_MODEL', DEFAULT_MODEL).strip() or DEFAULT_MODEL
    voice = os.getenv('GEMINI_LIVE_VOICE', DEFAULT_VOICE).strip() or DEFAULT_VOICE
    speech_lang = 'hi-IN' if lang in ('hi', 'hinglish') else 'en-IN'
    headers = {'x-goog-api-key': key, 'Content-Type': 'application/json'}
    create_body = {
        'model': model,
        'store': False,
        'system_instruction': _system_instruction(lang),
        'tools': TOOL_DECLARATIONS,
        'generation_config': {
            'thinking_level': 'minimal',  # Lowest latency on Live Interactions (must be lowercase)
            'speech_config': [{'voice': voice, 'language': speech_lang}],
        },
    }
    resp = requests.post(f'{BASE_URL}/interactions', headers=headers, json=create_body, timeout=15)
    if resp.status_code == 429:
        logging.warning('Gemini Live rate limited HTTP 429: %s', resp.text[:200])
        raise RuntimeError('HD voice daily limit reached (free tier: 20 sessions/day). Please switch to Standard mode or try again later.')
    if resp.status_code != 200:
        logging.warning('Gemini Live create failed HTTP %s: %s', resp.status_code, resp.text[:240])
        raise RuntimeError(f'HD voice session creation failed (HTTP {resp.status_code}).')
    data = resp.json()
    interaction_id = data.get('id')
    if not interaction_id:
        raise RuntimeError('Gemini Live response did not include an interaction ID.')
    tok_resp = requests.post(
        f'{BASE_URL}/interactions/{interaction_id}/auth_tokens',
        headers=headers,
        json={},
        timeout=10,
    )
    if tok_resp.status_code != 200:
        logging.warning('Gemini Live auth_token failed HTTP %s: %s', tok_resp.status_code, tok_resp.text[:240])
        raise RuntimeError(f'Gemini Live token creation failed (HTTP {tok_resp.status_code}).')
    tok_data = tok_resp.json()
    auth_token = tok_data.get('auth_token') or tok_data.get('authToken')
    if not auth_token:
        raise RuntimeError('Gemini Live response did not include an auth_token.')
    return {
        'interactionId': interaction_id,
        'authToken': auth_token,
        'model': model,
        'voice': voice,
    }


def _weekday_index(name: str | None) -> int | None:
    if not name:
        return None
    low = str(name).strip().lower()
    if low == 'today':
        return care.now().weekday()
    if low == 'tomorrow':
        return (care.now() + dt.timedelta(days=1)).weekday()
    for i, d in enumerate(care.days):
        if d.lower().startswith(low[:3]):
            return i
    return None


def _doc_dict(doc) -> dict[str, Any]:
    doc_id, name, spec, weekdays, start, end, fee = doc
    day_names = [care.days[int(i)] for i in str(weekdays) if i.isdigit() and 0 <= int(i) < 7]
    return {
        'id': doc_id,
        'name': f'Dr. {name}',
        'surname': name,
        'specialty': spec,
        'days': day_names,
        'hours': f'{care.clock(int(start))} to {care.clock(int(end))}',
        'fee_rupees': int(fee),
    }


def execute_tool(sid: str, name: str, arguments: dict[str, Any] | None, *, lang: str = 'en', mailbox: str | None = None) -> dict[str, Any]:
    """Execute a Gemini Live tool call against Vani's live database."""
    args = arguments if isinstance(arguments, dict) else {}

    if name == 'emergency_guidance':
        import booking_forms
        booking_forms.clear(sid)
        symptom_match.clear_context(sid)
        try:
            booking.end(sid)
        except Exception:
            pass
        msg = symptom_match.emergency_reply(lang)
        return {
            'result': {'emergency': True, 'guidance': msg},
            'ui': {'reply': msg, 'safety': True, 'step': ''},
        }

    if name == 'find_doctors':
        query = str(args.get('query') or '').strip()
        weekday = _weekday_index(args.get('weekday'))
        raw_hour = args.get('hour')
        hour_val = float(raw_hour) if isinstance(raw_hour, (int, float)) else None
        excluded = {str(x).strip().lower().replace('dr.', '').replace('dr ', '').strip() for x in (args.get('exclude_names') or [])}
        with care.connect(readonly=True) as c:
            docs = care._cached_rows(c, 'doctors', 60)
        # Match by explicit name first, then specialty/symptom
        direct = symptom_match.match_doctor(docs, query)
        spec_info = symptom_match.identify_specialty(query)
        spec_key = spec_info[0] if spec_info else (direct[2].lower() if direct else None)
        if spec_key:
            pool = [d for d in docs if spec_key in d[2].lower()]
        else:
            pool = [direct] if direct else []
        fallback_gp = False
        if not pool and (symptom_match.is_symptom_statement(query) or symptom_match.identify_specialty(query)):
            pool = symptom_match.doctors_for_specialty(docs, 'general')
            fallback_gp = bool(pool)
        if not pool:
            return {
                'result': {
                    'found': False,
                    'exact_time_match': False,
                    'recommended_doctor': None,
                    'instruction': 'No doctor or symptom matched this query. Do NOT suggest a doctor or apologize for symptoms; handle the caller\'s actual request (booking, form, payment link, or lookup).',
                },
            }
        pool_filtered = [d for d in pool if d[1].lower() not in excluded]
        # Prefer doctors actually working on requested weekday/hour
        available_now = [d for d in pool_filtered if symptom_match._doctor_works_at(d, weekday, hour_val)]
        chosen_list = available_now if available_now else pool_filtered
        exact_match = bool(available_now) if (weekday is not None or hour_val is not None) else True
        if chosen_list:
            top = chosen_list[0]
            symptom_match.update_context(
                sid,
                doctor_id=top[0],
                doctor_name=top[1],
                specialty=top[2],
                specialty_key=spec_key or 'general',
                preferred_hour=hour_val,
                last_symptom_at=symptom_match.time.monotonic(),
            )
        return {
            'result': {
                'exact_time_match': exact_match,
                'fallback_to_general_physician': fallback_gp,
                'recommended_doctor': _doc_dict(chosen_list[0]) if chosen_list else None,
                'other_options_count': max(0, len(chosen_list) - 1),
                'instruction': 'Recommend ONLY recommended_doctor to the caller. Do NOT list multiple doctors at once.',
            },
        }

    if name == 'get_available_slots':
        doc_name = str(args.get('doctor_name') or '').strip()
        pref_day = str(args.get('preferred_day') or '').strip()
        with care.connect(readonly=True) as c:
            docs = care._cached_rows(c, 'doctors', 60)
            doc = symptom_match.match_doctor(docs, doc_name)
            if not doc:
                return {'result': {'found': False, 'message': f'No doctor matched "{doc_name}".'}}
            d = {'service': 'Doctor', 'resource': doc[0]}
            # Enforce the same lead time as online Razorpay holds (no double-bounce!)
            min_start = booking.stamp() + 1080
            after = min_start
            if pref_day:
                day = care.date_for(pref_day.lower())
                if day:
                    after = max(min_start, services.epoch(str(day), '00:00') - 1)
            slots = []
            cursor = after
            for _ in range(4):
                nxt = services.next_slot(c, d, cursor)
                if not nxt:
                    break
                if services.available(c, dict(d), nxt):
                    slots.append(services.when(nxt))
                cursor = nxt
        return {
            'result': {
                'found': True,
                'doctor': _doc_dict(doc),
                'nearest_available_slot': slots[0] if slots else None,
                'open_slots_ist': slots,
                'instruction': 'Offer ONLY nearest_available_slot first.',
            },
        }

    if name == 'hospital_info':
        question = str(args.get('question') or '').strip()
        res = care.answer(question, readonly=True, public=True)
        return {'result': {'answer': res.get('reply', ''), 'topic': res.get('topic', '')}}

    if name == 'book_and_email_payment_link':
        import checkout, durable_jobs, labs, payment_email, booking_forms, re as _re
        raw_email = str(args.get('email') or '').strip()
        addr = payment_email.address(raw_email) or payment_email.extract_email(raw_email)
        if not addr:
            return {'result': {'ok': False, 'error': f'Invalid email "{raw_email}". Spell it back and ask the caller to confirm.'}}
        if not payment_email.configured():
            return {'result': {'ok': False, 'error': 'Email delivery is unavailable right now.'}}
        if not checkout.enabled():
            return {'result': {'ok': False, 'error': 'Online payment is unavailable right now. Offer send_booking_form_email or pay at reception.'}}
        pname = ' '.join(str(args.get('patient_name') or '').split()).title()
        if not 2 <= len(pname) <= 60:
            return {'result': {'ok': False, 'error': 'Ask for the patient full name (2-60 characters).'}}
        mobile = _re.sub(r'\D', '', str(args.get('mobile') or ''))
        if not _re.fullmatch(r'(?:91)?[6-9]\d{9}', mobile):
            return {'result': {'ok': False, 'error': 'Ask for a valid 10-digit Indian mobile number.'}}
        mobile = mobile[-10:]

        svc = str(args.get('service') or '').strip().title()
        if not svc:
            if args.get('lab_test'):
                svc = 'Lab'
            elif args.get('bed_type'):
                svc = 'Bed'
            elif args.get('pickup') or args.get('destination'):
                svc = 'Ambulance'
            else:
                svc = 'Doctor'
        if svc not in ('Doctor', 'Lab', 'Bed', 'Ambulance'):
            svc = 'Doctor'

        day_str = str(args.get('preferred_day') or '').strip()
        time_str = str(args.get('preferred_time') or '').strip()
        day_dt = care.date_for(day_str.lower()) if day_str else None
        hour_val = symptom_match.parse_flexible_hour(time_str) if time_str else None
        now_ts = booking.stamp()
        start_ts = None
        if day_dt and hour_val is not None:
            h_int = int(hour_val)
            m_int = round((hour_val - h_int) * 60)
            if m_int not in (0, 30):
                m_int = 0 if m_int < 15 else (30 if m_int < 45 else 0)
                if round((hour_val - h_int) * 60) >= 45:
                    h_int += 1
            start_ts = services.epoch(str(day_dt), f'{h_int:02d}:{m_int:02d}')

        if svc == 'Doctor' and (not day_dt or hour_val is None):
            return {'result': {'ok': False, 'error': 'Please confirm both the exact day and time (for example, Tuesday at 11 AM).'}}
        if svc == 'Doctor' and start_ts <= now_ts + 1080:
            nearest = []
            with care.connect(readonly=True) as c:
                docs = c.select('doctors', order=[('id', 1)]).fetchall()
                doc = symptom_match.match_doctor(docs, str(args.get('doctor_name') or ''))
                if doc:
                    cursor = now_ts + 1080
                    for _ in range(2):
                        nxt = services.next_slot(c, {'service': 'Doctor', 'resource': doc[0]}, cursor)
                        if not nxt:
                            break
                        nearest.append(services.when(nxt))
                        cursor = nxt
            return {
                'result': {
                    'ok': False,
                    'error': 'That time has already passed or is too soon for an online hold.',
                    'nearest_available_slots': nearest,
                    'nearest_available_slot': nearest[0] if nearest else None,
                },
            }

        def _reserve_and_queue(c):
            if svc == 'Doctor':
                doc_name = str(args.get('doctor_name') or '').strip()
                docs = c.select('doctors', order=[('id', 1)]).fetchall()
                doc = symptom_match.match_doctor(docs, doc_name)
                if not doc:
                    return {'ok': False, 'error': f'No doctor matched "{doc_name}".'}
                h_check = int(hour_val)
                m_check = round((hour_val - h_check) * 60)
                if str(day_dt.weekday()) not in str(doc[3]) or not (int(doc[4]) <= h_check < int(doc[5])):
                    nxt = services.next_slot(c, {'service': 'Doctor', 'resource': doc[0]}, now_ts + 1080)
                    days_text = symptom_match._format_days(str(doc[3]))
                    return {
                        'ok': False,
                        'nearest_available_slot': services.when(nxt) if nxt else None,
                        'nearest_available_slots': [services.when(nxt)] if nxt else [],
                        'error': (
                            f'Dr. {doc[1]} ({doc[2]}) does NOT work on {day_dt.strftime("%A")} at {symptom_match._format_hour(h_check + m_check / 60)}. '
                            f'Available {days_text} from {care.clock(int(doc[4]))} to {care.clock(int(doc[5]))}.'
                            + (f' Nearest open slot is {services.when(nxt)}.' if nxt else '')
                        ),
                    }
                cand = {
                    'service': 'Doctor', 'resource': doc[0], 'action': 'book',
                    'start': start_ts, 'name': pname, 'mobile': mobile,
                }
                if not services.available(c, cand, start_ts):
                    nxt = services.next_slot(c, {'service': 'Doctor', 'resource': doc[0]}, max(now_ts + 1080, start_ts))
                    return {
                        'ok': False,
                        'nearest_available_slot': services.when(nxt) if nxt else None,
                        'nearest_available_slots': [services.when(nxt)] if nxt else [],
                        'error': f'That slot is already taken. ' + (f'Nearest open slot with Dr. {doc[1]} is {services.when(nxt)}.' if nxt else 'Ask for another day/time.'),
                    }
                ref = services.apply(c, cand)
                if not ref:
                    nxt = services.next_slot(c, {'service': 'Doctor', 'resource': doc[0]}, max(now_ts + 1080, start_ts))
                    return {'ok': False, 'nearest_available_slot': services.when(nxt) if nxt else None,
                            'error': 'That slot was just taken. ' + (f'Nearest open slot is {services.when(nxt)}.' if nxt else 'Please pick another time.')}
                c.update('appointments', {'status': 'Awaiting payment'}, {'id': ref})
                fee = int(cand['fee'])
                label = f'Dr. {doc[1]}'
                spec = doc[2]
                slot_ts = start_ts
                needs_approval = False

            elif svc == 'Lab':
                raw_test = str(args.get('lab_test') or args.get('doctor_name') or '').strip()
                test = labs.identify(raw_test.lower()) or (raw_test if raw_test in labs.TESTS else None)
                if not test or test == 'Blood test':
                    options = [f'{k} (Rs {v})' for k, v in list(labs.BLOOD_TEST_PRICES.items())[:8]]
                    return {
                        'ok': False,
                        'blood_test_options': options,
                        'error': (
                            'Ask the caller WHICH specific blood test they need before quoting a price or creating a payment link. '
                            'Examples: ' + ', '.join(options) + '.'
                        ),
                    }
                # Ensure the newly added blood tests exist in services even on fresh MongoDB instances
                labs.seed_services(c)
                care._STATIC_CACHE.pop('services', None)
                cand = {'service': 'Lab', 'resource': test, 'action': 'book', 'name': pname, 'mobile': mobile}
                slot_ts = start_ts if (start_ts and start_ts > now_ts + 1080) else services.next_slot(c, cand, now_ts + 1080)
                if not slot_ts or not services.available(c, cand, slot_ts):
                    nxt = services.next_slot(c, {'service': 'Lab', 'resource': test}, max(now_ts + 1080, start_ts or 0))
                    return {
                        'ok': False,
                        'nearest_available_slot': services.when(nxt) if nxt else None,
                        'nearest_available_slots': [services.when(nxt)] if nxt else [],
                        'error': f'That lab slot is unavailable. ' + (f'Nearest open slot for {test} is {services.when(nxt)}.' if nxt else 'Please pick another time.'),
                    }
                cand['start'] = slot_ts
                ref = services.apply(c, cand)
                if not ref:
                    return {'ok': False, 'error': 'That lab slot was just taken. Please pick another time.'}
                c.update('labs', {'status': 'Awaiting payment'}, {'id': ref})
                fee = int(cand['fee'])
                label = test
                spec = cand.get('department', 'Pathology Lab')
                needs_approval = False

            elif svc == 'Bed':
                kind = str(args.get('bed_type') or 'General').strip().title()
                if kind == 'Icu':
                    kind = 'ICU'
                if kind not in booking.KINDS:
                    return {'ok': False, 'error': 'Choose bed type: General, Private, ICU, or Emergency.'}
                days_val = int(args.get('days') or 1)
                if not 1 <= days_val <= 30:
                    return {'ok': False, 'error': 'Stay duration must be between 1 and 30 days.'}
                age_val = int(args.get('age') if args.get('age') is not None else -1)
                if not 0 <= age_val <= 120:
                    return {'ok': False, 'error': 'Please provide the patient age (0-120) for bed booking.'}
                slot_ts = start_ts if (start_ts and start_ts > now_ts) else (now_ts + 3600)
                draft = {'kind': kind, 'arrival': slot_ts, 'days': days_val}
                if not booking.allocate(c, f'LIVE-{sid[:16]}', draft):
                    avail, _ = booking._available_summary(c, exclude=kind, start=slot_ts, end=slot_ts + days_val * 86400)
                    return {'ok': False, 'error': f'All {kind} beds are full for those dates.' + (f' Available: {", ".join(avail)}.' if avail else '')}
                ref = draft['id']
                needs_approval = kind in ('ICU', 'Emergency')
                c.update('bookings', {
                    'patient': pname, 'age': age_val, 'mobile': mobile,
                    'status': 'Pending approval' if needs_approval else 'Awaiting payment',
                    'expires': min(now_ts + 960, slot_ts + days_val * 86400),
                }, {'id': ref})
                fee = int(draft['total'])
                label = f"{kind} bed {draft['bed']} ({days_val} day{'s' if days_val != 1 else ''})"
                spec = 'Inpatient'

            else:  # Ambulance
                pickup = ' '.join(str(args.get('pickup') or '').split())
                dest = ' '.join(str(args.get('destination') or '').split())
                if len(pickup) < 3 or len(dest) < 3:
                    return {'ok': False, 'error': 'Please provide both pickup and destination addresses.'}
                cand = {'service': 'Ambulance', 'action': 'book', 'pickup': pickup, 'destination': dest, 'name': pname, 'mobile': mobile}
                slot_ts = start_ts if (start_ts and start_ts > now_ts + 1080) else services.next_slot(c, cand, now_ts + 1080)
                if not slot_ts or not services.available(c, cand, slot_ts):
                    return {'ok': False, 'error': 'No ambulance is available at that time. Please pick another time.'}
                cand['start'] = slot_ts
                ref = services.apply(c, cand)
                if not ref:
                    return {'ok': False, 'error': 'Ambulance was just booked. Please pick another time.'}
                c.update('trips', {'status': 'Awaiting payment'}, {'id': ref})
                fee = int(cand['fee'])
                label = cand['label']
                spec = 'Ambulance'
                needs_approval = False

            deposit = min(fee, 500)
            hold_until = min(now_ts + 960, slot_ts - 60) if svc != 'Bed' else (now_ts + 960)
            soft_hold_until = now_ts + 600
            owner = f'form-LIVE-{ref}'
            if not needs_approval:
                c.insert('desk_payments', {
                    'reference': ref, 'token': owner, 'amount': deposit, 'state': 'Pending',
                    'booking_state': 'awaiting_payment', 'hold_until': hold_until,
                    'notify_email': addr, 'preference': 'Email', 'mode': checkout.mode(),
                })
                job = durable_jobs.enqueue(c, 'create_email_link', ref, dict(owner=owner, reference=ref))
                durable_jobs.enqueue(c, 'expire_hold', f'{ref}:{hold_until}', dict(reference=ref), hold_until)
            else:
                job = None
            return {
                'ok': True, 'reference': ref, 'owner': owner, 'job': job,
                'doctor': label, 'specialty': spec, 'service': svc,
                'when': services.when(slot_ts), 'deposit': deposit, 'fee': fee,
                'email': addr, 'holdUntil': hold_until, 'softHoldUntil': soft_hold_until,
                'needsApproval': needs_approval,
            }

        saved = care.transact(_reserve_and_queue, timeout=18, max_attempts=16)
        if not saved.get('ok'):
            return {'result': saved}

        booking_forms.clear(sid)
        try:
            booking.end(sid)
        except Exception:
            pass
        ref = saved['reference']
        owner = saved['owner']
        if saved.get('needsApproval'):
            msg = f"Request {booking_forms.speak_id(ref)} for {saved['doctor']} is submitted and waiting for staff approval. No payment is due yet."
            return {'result': {'ok': True, 'needs_approval': True, 'reference': ref, 'message': msg},
                    'ui': {'reply': msg, 'booking': ref, 'step': ''}}

        symptom_match.update_context(
            sid,
            pending_ref=ref,
            pending_owner=owner,
            pending_email=addr,
            pending_doctor=saved['doctor'],
            pending_when=saved['when'],
            soft_hold_until=saved['softHoldUntil'],
            last_symptom_at=symptom_match.time.monotonic(),
        )
        link_url = None
        delivery_state = 'queued'
        try:
            res_link = checkout.request(owner, dict(action='link', reference=ref))
            link_url = res_link.get('link')
            import notifications
            mail_job = care.transact(lambda c: notifications.queue_link(c, ref, owner, 'Email', addr), guards=[])
            durable_jobs.run_specific(mail_job)
            delivery_state = 'sent'
        except Exception as exc:
            logging.warning('Direct payment link delivery fallback ref=%s cause=%s msg=%s', ref, type(exc).__name__, str(exc)[:180])
            try:
                checkout.start_form_job(saved['job'])
            except Exception:
                pass
        masked = booking_forms.mask_email(addr)
        if delivery_state == 'sent':
            reply = (
                f"Your slot for {saved['doctor']} on {saved['when']} IST is held for you for 10 minutes (reference {booking_forms.speak_id(ref)}). "
                f"I've emailed the {saved['deposit']} rupee payment link to {masked}. "
                "Please complete the payment within 10 minutes, otherwise the slot will be released to someone else."
            )
        else:
            reply = (
                f"Your slot for {saved['doctor']} on {saved['when']} IST is held for you for 10 minutes (reference {booking_forms.speak_id(ref)}). "
                f"I couldn't confirm the email delivery to {masked} yet — "
                + (f"you can use the payment link shown on screen, or " if link_url else '')
                + "ask me to resend the payment link."
            )
        return {
            'result': {
                'ok': True,
                'status': 'held_awaiting_payment',
                'confirmed': False,
                'hold_minutes': 10,
                'reference': ref,
                'service': saved['service'],
                'doctor': saved['doctor'],
                'when': saved['when'],
                'deposit_rupees': saved['deposit'],
                'fee_rupees': saved['fee'],
                'email_masked': masked,
                'payment_link': link_url,
                'delivery_state': delivery_state,
                'message': reply,
            },
            'ui': {
                'reply': reply,
                'booking': ref,
                'link': link_url,
                'emailPreview': addr,
                'holdUntil': saved['softHoldUntil'],
                'step': 'checkout',
            },
        }

    if name == 'check_payment_status':
        import checkout, durable_jobs, notifications, booking_forms
        ctx = symptom_match.get_context(sid)
        req_ref = str(args.get('reference') or '').strip().upper()
        ref = req_ref or ctx.get('pending_ref') or ''
        owner = '' if req_ref and req_ref != ctx.get('pending_ref') else (ctx.get('pending_owner') or '')
        with care.connect(readonly=True) as c:
            if ref and not owner:
                row = c.select('desk_payments', ['token'], {'reference': ref}, limit=1).fetchone()
                if not row:
                    return {'result': {'ok': False, 'message': f'I could not find a payment record for reference {ref}.'}}
                owner = row[0]
            if not ref:
                # Fallback: check desk_payments under this call's desk token
                import desk
                tok = desk.token(sid)
                row = c.select('desk_payments', ['reference', 'token'], {'token': tok}, order=[('_order', -1)], limit=1).fetchone()
                if not row:
                    return {'result': {'ok': False, 'message': 'No pending payment hold found for this call yet.'}}
                ref, owner = row[0], row[1]
            p = checkout.get(c, ref, owner)
        if not p:
            return {'result': {'ok': False, 'message': f'No payment record found for {ref}.'}}
        try:
            checked = checkout.reconcile(p)
        except Exception as exc:
            logging.warning('check_payment_status reconcile failed (%s)', type(exc).__name__)
            return {'result': {'ok': False, 'message': 'Could not reach the payment gateway right now. Please try checking again in a moment.'}}

        if checked.get('paid'):
            # Ensure ONE confirmation email is queued and sent immediately
            conf_sent = False
            try:
                def _queue_conf(c):
                    return notifications.enqueue_due(c)
                queued_jobs = care.transact(_queue_conf, guards=[]) or []
                for jid in queued_jobs:
                    durable_jobs.run_specific(jid)
                conf_sent = True
            except Exception as exc:
                logging.warning('Confirmation email send warning (%s)', type(exc).__name__)
            masked = booking_forms.mask_email(p.get('notify_email') or ctx.get('pending_email') or '')
            doc_label = ctx.get('pending_doctor') or 'your doctor'
            when_label = ctx.get('pending_when') or ''
            when_txt = f' on {when_label} IST' if when_label else ''
            msg = (
                f"Yes, your payment of {checked['amount']} rupees is verified! "
                f"Your appointment {booking_forms.speak_id(ref)} with {doc_label}{when_txt} is now permanently confirmed."
                + (f" I've sent your confirmation email to {masked}." if masked else '')
            )
            symptom_match.update_context(sid, pending_ref=None, pending_owner=None)
            return {
                'result': {
                    'ok': True, 'paid': True, 'confirmed': True,
                    'reference': ref, 'amount_rupees': checked['amount'],
                    'confirmation_email_sent': conf_sent, 'email_masked': masked,
                    'message': msg,
                },
                'ui': {'reply': msg, 'paidReference': ref, 'booking': ref, 'step': ''},
            }

        if checked.get('state') == 'Expired':
            msg = f"The hold for {booking_forms.speak_id(ref)} has expired and the slot was released. Would you like me to check the nearest available slot?"
            return {
                'result': {'ok': True, 'paid': False, 'expired': True, 'reference': ref, 'message': msg},
                'ui': {'reply': msg, 'step': ''},
            }

        soft_until = int(ctx.get('soft_hold_until') or checked.get('hold_until') or 0)
        secs_left = max(0, soft_until - int(time.time())) if soft_until else 0
        mins_left = max(1, (secs_left + 59) // 60) if secs_left > 0 else 0
        if secs_left > 0:
            msg = (
                f"Payment is not updated yet for {booking_forms.speak_id(ref)} — we have not received your payment on Razorpay. "
                f"Kindly complete the payment using the link sent to your email to proceed. "
                f"Your slot is held for about {mins_left} more minute{'s' if mins_left != 1 else ''}."
            )
        else:
            msg = (
                f"Payment is not updated yet for {booking_forms.speak_id(ref)} — we have not received your payment on Razorpay, "
                "and the 10-minute hold window has passed. Kindly complete the payment if the link is still active, or ask for the next available slot."
            )
        return {
            'result': {
                'ok': True, 'paid': False, 'confirmed': False,
                'state': checked.get('state'), 'reference': ref,
                'minutes_remaining': mins_left, 'message': msg,
            },
            'ui': {'reply': msg, 'step': 'checkout'},
        }

    if name == 'start_booking_lookup':
        import email_lookup, re as _re
        raw_id = str(args.get('booking_id') or '').strip()
        if not raw_id:
            return {'result': {'ok': False, 'message': 'Please share your booking ID (for example, A15 or VAN-1001).'}}
        candidates = [raw_id]
        digits = _re.sub(r'\D', '', raw_id)
        # STT frequently hears spoken "A 15" as "815" or "eight fifteen"
        if digits and _re.fullmatch(r'\d{1,4}', raw_id.replace(' ', '')):
            candidates.append(f'A{digits.zfill(2)}')
            if digits.startswith('8') and len(digits) >= 2:
                candidates.append(f'A{digits[1:].zfill(2)}')
            candidates.append(f'VAN-{digits}')
            candidates.append(f'LAB-{digits}')
        chosen_id = raw_id
        with care.connect(readonly=True) as c:
            for cand_id in candidates:
                up = cand_id.upper()
                if email_lookup._booking_record(c, up):
                    chosen_id = up
                    break
        email_lookup.clear(sid)
        res = email_lookup.route(sid, chosen_id, lang) or {}
        ok = res.get('step') == 'lookup-otp'
        ui = {k: res[k] for k in ('reply', 'step', 'service', 'emailPreview') if k in res}
        return {
            'result': {
                'ok': ok,
                'otp_sent': ok,
                'email_masked': res.get('emailPreview', ''),
                'message': res.get('reply', 'Could not start booking lookup. Please check the booking ID.'),
            },
            'ui': ui,
        }

    if name == 'verify_booking_lookup_otp':
        import email_lookup
        code = str(args.get('code') or '').strip()
        res = email_lookup.route(sid, code, lang) or {}
        verified = bool(res.get('verified'))
        ui = {k: res[k] for k in ('reply', 'step', 'service', 'verified', 'booking') if k in res}
        return {
            'result': {
                'ok': verified,
                'verified': verified,
                'bookings': res.get('bookings', []) if verified else [],
                'message': res.get('reply', 'Please say or type the 6-digit OTP sent to your email.'),
            },
            'ui': ui,
        }

    if name == 'send_booking_form_email':
        import booking_forms, payment_email
        raw_email = str(args.get('email') or '').strip()
        addr = payment_email.address(raw_email) or payment_email.extract_email(raw_email)
        if not addr:
            return {
                'result': {'ok': False, 'error': f'Invalid email address "{raw_email}". Ask the caller to spell it again.'},
            }
        if not payment_email.configured():
            return {
                'result': {'ok': False, 'error': 'Email delivery is not configured on the server right now.'},
            }
        svc = str(args.get('service') or 'Doctor').strip().title()
        if svc not in ('Doctor', 'Bed', 'Lab', 'Ambulance'):
            svc = 'Doctor'
        prefill: dict[str, Any] = {}
        # Carry over any fields already collected in an active draft before clearing it
        try:
            with care.connect(readonly=True) as c:
                d_row = c.select('booking_calls', ['state'], {'session': sid}).fetchone()
                if d_row:
                    import json as _json
                    d_obj = _json.loads(d_row[0])
                    for k in ('name', 'age', 'mobile', 'kind', 'days'):
                        if d_obj.get(k) is not None:
                            prefill[k] = d_obj[k]
                    if d_obj.get('resource') and d_obj.get('service') == 'Doctor':
                        prefill['doctor'] = d_obj['resource']
                    if d_obj.get('start'):
                        prefill['arrival'] = dt.datetime.fromtimestamp(d_obj['start'], care.now().tzinfo).strftime('%Y-%m-%dT%H:%M')
                doc_name = str(args.get('doctor_name') or '').strip()
                if doc_name:
                    docs = care._cached_rows(c, 'doctors', 60)
                    doc = symptom_match.match_doctor(docs, doc_name)
                    if doc:
                        prefill['doctor'] = doc[0]
        except Exception:
            pass
        if args.get('patient_name'):
            prefill['name'] = str(args['patient_name']).strip().title()
        if isinstance(args.get('age'), (int, float)) and 0 <= int(args['age']) <= 120:
            prefill['age'] = int(args['age'])
        if args.get('mobile'):
            import re as _re
            mob = _re.sub(r'\D', '', str(args['mobile']))
            if _re.fullmatch(r'(?:91)?[6-9]\d{9}', mob):
                prefill['mobile'] = mob[-10:]
        day_str = str(args.get('preferred_day') or '').strip()
        time_str = str(args.get('preferred_time') or '').strip()
        if day_str:
            day_dt = care.date_for(day_str.lower())
            if day_dt:
                hh = symptom_match.parse_flexible_hour(time_str) if time_str else 10.0
                if hh is None:
                    hh = 10.0
                h_int = int(hh)
                m_int = round((hh - h_int) * 60)
                prefill['arrival'] = f'{day_dt}T{h_int:02d}:{m_int:02d}'
        # Clear stuck SMS draft cleanly
        booking_forms.clear(sid)
        try:
            booking.end(sid)
        except Exception:
            pass
        try:
            created = booking_forms.create_and_email(addr, svc, prefill)
        except Exception as exc:
            logging.warning('send_booking_form_email failed (%s)', type(exc).__name__)
            return {
                'result': {'ok': False, 'error': f'Could not send email right now ({type(exc).__name__}).'},
            }
        rid = created['id']
        masked = booking_forms.mask_email(addr)
        symptom_match.update_context(
            sid,
            last_form_req_id=rid,
            last_form_email=addr,
            last_symptom_at=symptom_match.time.monotonic(),
        )
        reply = f'Sent the pre-filled {svc.lower()} booking form to {masked}. Your unique ID is {booking_forms.speak_id(rid)}.'
        return {
            'result': {'ok': True, 'req_id': rid, 'email_masked': masked, 'email': addr, 'message': reply},
            'ui': {'reply': reply, 'formRequestId': rid, 'emailPreview': addr, 'step': ''},
        }

    if name == 'send_payment_link_for_booking':
        import booking_forms, checkout, durable_jobs, notifications, payment_email
        if not payment_email.configured():
            return {'result': {'ok': False, 'message': 'Email delivery is unavailable right now. Please contact reception.'}}
        ctx = symptom_match.get_context(sid)
        raw_ref = str(args.get('reference') or '').strip().upper().replace(' ', '')
        if not raw_ref:
            raw_ref = ctx.get('pending_ref') or ctx.get('last_form_req_id') or ''
        if not raw_ref:
            return {'result': {'ok': False, 'message': 'Please share your form ID (like REQ-7445) or booking ID (like VAN-1022) so I can send the payment link.'}}
        clean_ref = booking_forms.extract_id(raw_ref) or raw_ref
        with care.connect(readonly=True) as c:
            ref = clean_ref
            if clean_ref.startswith('REQ-') and c.has_table('booking_forms'):
                frow = c.select('booking_forms', ['reference', 'email', 'state', 'expires'], {'id': clean_ref}).fetchone()
                if not frow:
                    return {'result': {'ok': False, 'message': f'I could not find form {booking_forms.speak_id(clean_ref)}. Please check the ID from your email.'}}
                linked_ref, f_email, f_state, f_exp = frow
                if not linked_ref:
                    if f_exp and int(f_exp) < int(time.time()):
                        msg = f'Form {booking_forms.speak_id(clean_ref)} expired before submission. Would you like me to send a fresh booking form?'
                    else:
                        msg = f'I can see form {booking_forms.speak_id(clean_ref)} has not been submitted yet. Please finish and submit the link sent to {booking_forms.mask_email(f_email)}, then tell me.'
                    return {'result': {'ok': False, 'submitted': False, 'req_id': clean_ref, 'message': msg}, 'ui': {'reply': msg}}
                ref = linked_ref
            prow = c.select('desk_payments', ['token', 'state', 'amount', 'notify_email', 'link_id', 'link_url', 'hold_until'],
                            {'reference': ref}, limit=1).fetchone()
            if not prow:
                return {'result': {'ok': False, 'message': f'No pending payment was found for {booking_forms.speak_id(ref)}.'}}
            owner, p_state, amount, notify_email, link_id, link_url, hold_until = prow
            p = checkout.get(c, ref, owner)
        if p_state in ('Test paid', 'Paid'):
            msg = f'Payment for {booking_forms.speak_id(ref)} is already verified and confirmed! Check your email for your QR pass.'
            return {'result': {'ok': True, 'paid': True, 'reference': ref, 'message': msg}, 'ui': {'reply': msg, 'paidReference': ref}}
        if p_state != 'Pending':
            msg = f'Booking {booking_forms.speak_id(ref)} is currently marked as {p_state}. Please contact reception or start a new booking.'
            return {'result': {'ok': False, 'state': p_state, 'reference': ref, 'message': msg}, 'ui': {'reply': msg}}
        if hold_until and int(hold_until) <= int(time.time()):
            msg = f'The payment hold for {booking_forms.speak_id(ref)} has expired. Would you like me to check the nearest available slot?'
            return {'result': {'ok': False, 'expired': True, 'reference': ref, 'message': msg}, 'ui': {'reply': msg}}
        if not notify_email and not args.get('email'):
            return {'result': {'ok': False, 'message': f'No email address is attached to {booking_forms.speak_id(ref)}. Please provide your email address.'}}
        target_email = notify_email
        if args.get('email'):
            raw_override = str(args.get('email') or '').strip()
            parsed_override = payment_email.address(raw_override) or payment_email.extract_email(raw_override)
            if not parsed_override:
                return {'result': {'ok': False, 'message': f'Email "{raw_override}" looks invalid. Please spell it out again.'}}
            target_email = parsed_override
        if not checkout.enabled():
            return {'result': {'ok': False, 'message': 'Online payments are unavailable right now. Please pay at reception.'}}
        try:
            if not link_url:
                if owner.startswith('form-') and p.get('provider_request') and not p.get('link_id'):
                    try:
                        checkout.recover_form_link(p)
                        with care.connect(readonly=True) as c:
                            p = checkout.get(c, ref, owner)
                            link_id = p.get('link_id')
                            link_url = p.get('link_url')
                    except Exception as rec_exc:
                        logging.warning('recover_form_link skipped ref=%s cause=%s', ref, type(rec_exc).__name__)
                if not link_url and not p.get('order_id'):
                    res_link = checkout.request(owner, dict(action='link', reference=ref))
                    link_url = res_link.get('link')
                    with care.connect(readonly=True) as c:
                        p = checkout.get(c, ref, owner)
                        link_id = p.get('link_id') or p.get('order_id')
            # Use a 15-second bucketed resend key so explicit resend requests actually send
            # instead of silently reusing an already-done or retry-backoff job.
            resend_key = f'resend:{ref}:{link_id}:{int(time.time()) // 15}:{target_email}'
            mail_job = care.transact(lambda c: notifications.queue_link(c, ref, owner, 'Email', target_email, key=resend_key), guards=[])
            ran = durable_jobs.run_specific(mail_job)
            if not ran:
                raise RuntimeError('Resend job already ran or could not be claimed')
        except Exception as exc:
            err_kind = type(exc).__name__
            err_msg = str(exc)[:180]
            logging.warning('send_payment_link_for_booking failed ref=%s cause=%s msg=%s', ref, err_kind, err_msg)
            masked_fallback = booking_forms.mask_email(target_email) if target_email else ''
            hint = (
                f' I have the link ready on screen ({ref}).' if link_url else ''
            )
            return {
                'result': {
                    'ok': False,
                    'reference': ref,
                    'error_kind': err_kind,
                    'payment_link': link_url,
                    'message': f'Could not email the payment link to {masked_fallback or "your email"} right now ({err_kind}).{hint} Please try again in a moment or contact reception.',
                },
                'ui': {'reply': f'I could not email the payment link right now ({err_kind}).{hint} Please try again in a moment or contact reception.', 'booking': ref, 'link': link_url} if link_url else None,
            }
        masked = booking_forms.mask_email(target_email)
        symptom_match.update_context(
            sid,
            pending_ref=ref,
            pending_owner=owner,
            pending_email=target_email,
            soft_hold_until=hold_until,
            last_symptom_at=symptom_match.time.monotonic(),
        )
        msg = (
            f'I have sent the {amount} rupee payment link for {booking_forms.speak_id(ref)} to {masked}. '
            'Please complete the payment before your hold expires, then tell me to verify it.'
        )
        return {
            'result': {
                'ok': True, 'reference': ref, 'amount_rupees': amount,
                'email_masked': masked, 'payment_link': link_url,
                'delivery_state': 'sent', 'message': msg,
            },
            'ui': {'reply': msg, 'booking': ref, 'link': link_url, 'emailPreview': target_email, 'holdUntil': hold_until, 'step': 'checkout'},
        }

    if name == 'hospital_booking_turn':
        message = str(args.get('message') or '').strip()
        res = public_api.answer(sid, message, '', lang, mailbox)
        ui = {
            k: res[k]
            for k in (
                'reply', 'step', 'service', 'holdUntil', 'emailPreview',
                'booking', 'paidReference', 'receptionReference', 'link',
                'safety', 'handoff', 'verified', 'afterHours', 'mobileSuffix',
                'formRequestId',
            )
            if k in res
        }
        return {'result': res, 'ui': ui}

    return {'result': {'error': f'Unknown tool: {name}'}}


def _sweep_chat(now: float) -> None:
    for key in [k for k, v in _CHAT_HISTORY.items() if v.get('expires', 0) <= now]:
        _CHAT_HISTORY.pop(key, None)
    if len(_CHAT_HISTORY) > _MAX_CHAT_SESSIONS:
        oldest = sorted(_CHAT_HISTORY.items(), key=lambda item: item[1].get('expires', 0))
        for k, _ in oldest[:len(_CHAT_HISTORY) - _MAX_CHAT_SESSIONS]:
            _CHAT_HISTORY.pop(k, None)


def clear_chat(sid: str | None) -> None:
    if not sid:
        return
    with _CHAT_LOCK:
        _CHAT_HISTORY.pop(sid, None)


def _gc_function_declarations() -> list[dict[str, Any]]:
    """Convert Live Interactions tool declarations into generateContent format."""
    return [
        {
            'name': t['name'],
            'description': t['description'],
            'parameters': t['parameters'],
        }
        for t in TOOL_DECLARATIONS
    ]


def converse_turn(sid: str, user_text: str, lang: str = 'en', *, timeout: float = 8.0, mailbox: str | None = None) -> dict[str, Any]:
    """Run a stateful Gemini tool-calling turn for Twilio phone and LiveKit calls.

    Uses ``GEMINI_API_KEY`` with the exact same live hospital snapshot and
    deterministic DB tools (including ``book_and_email_payment_link``).
    Falls back cleanly to ``public_api.answer()`` if Gemini is unconfigured or errors.
    """
    text = str(user_text or '').strip()
    if not text:
        return public_api.answer(sid, text, '', lang, mailbox, async_otp=True)

    # 1. Deterministic emergency check first (<1 ms, zero API dependency)
    import desk
    if desk.checker.check_sync(text).matched:
        out = execute_tool(sid, 'emergency_guidance', {'reason': text[:120]}, lang=lang, mailbox=mailbox)
        clear_chat(sid)
        return dict(out['ui'], topic='safety', source='Safety')

    key = os.getenv('GEMINI_API_KEY', '').strip()
    if not key:
        return public_api.answer(sid, text, '', lang, mailbox, async_otp=True)

    now = time.monotonic()
    with _CHAT_LOCK:
        _sweep_chat(now)
        sess = _CHAT_HISTORY.setdefault(sid, {'turns': [], 'expires': now + _CHAT_TTL})
        turns = list(sess['turns'])
        sess['expires'] = now + _CHAT_TTL

    turns.append({'role': 'user', 'parts': [{'text': text}]})
    if len(turns) > _MAX_CHAT_TURNS:
        turns = turns[-_MAX_CHAT_TURNS:]

    env_model = os.getenv('GEMINI_MODEL', '').strip()
    models = ([env_model] + [m for m in CHAT_FALLBACK_MODELS if m != env_model]) if env_model else list(CHAT_FALLBACK_MODELS)
    sys_prompt = _system_instruction(lang)
    tools_payload = [{'functionDeclarations': _gc_function_declarations()}]
    merged_ui: dict[str, Any] = {}
    used_model = models[0]

    try:
        work_turns = list(turns)
        deadline = time.monotonic() + max(timeout * 1.5, 7.5)
        for _hop in range(3):
            if time.monotonic() >= deadline:
                break
            resp = None
            for model in models:
                rem = deadline - time.monotonic()
                if rem < 0.8:
                    break
                used_model = model
                url = f'{BASE_URL}/models/{model}:generateContent'
                body = {
                    'system_instruction': {'parts': [{'text': sys_prompt}]},
                    'contents': work_turns,
                    'tools': tools_payload,
                    'generationConfig': {
                        'temperature': 0.2,
                        'maxOutputTokens': 240,
                        'thinkingConfig': {'thinkingBudget': 0},
                    },
                }
                req_timeout = min(timeout, max(1.0, rem))
                resp = requests.post(url, params={'key': key}, json=body, timeout=req_timeout)
                if resp.status_code == 400:
                    body['generationConfig'].pop('thinkingConfig', None)
                    resp = requests.post(url, params={'key': key}, json=body, timeout=req_timeout)
                if resp.status_code in (404, 429, 503):
                    logging.warning('converse_turn HTTP %s (%s), trying fallback model', resp.status_code, used_model)
                    continue
                break
            if resp is None or resp.status_code != 200:
                code = resp.status_code if resp is not None else 'none'
                logging.warning('converse_turn HTTP %s (%s)', code, used_model)
                return public_api.answer(sid, text, '', lang, mailbox, async_otp=True)
            data = resp.json()
            cands = data.get('candidates') or []
            if not cands:
                break
            content = cands[0].get('content') or {}
            parts = content.get('parts') or []
            fn_calls = [p['functionCall'] for p in parts if isinstance(p, dict) and 'functionCall' in p]
            if not fn_calls:
                reply = ' '.join(p.get('text', '') for p in parts if isinstance(p, dict) and p.get('text')).strip()
                if not reply:
                    break
                work_turns.append({'role': 'model', 'parts': [{'text': reply}]})
                # Persist only clean user/model text turns (compact history)
                clean_history = [
                    t for t in work_turns
                    if t.get('role') in ('user', 'model')
                    and any('text' in p for p in t.get('parts', []) if isinstance(p, dict))
                ][-_MAX_CHAT_TURNS:]
                with _CHAT_LOCK:
                    _CHAT_HISTORY[sid] = {'turns': clean_history, 'expires': time.monotonic() + _CHAT_TTL}
                out_res = {
                    'reply': reply,
                    'topic': merged_ui.get('topic') or 'doctors',
                    'source': 'Vani HD',
                    'detectedLang': lang,
                }
                for k, v in merged_ui.items():
                    if k != 'reply':
                        out_res[k] = v
                return out_res

            # Execute requested tool(s) and continue the loop
            work_turns.append({'role': 'model', 'parts': parts})
            fn_responses = []
            for fc in fn_calls:
                t_name = str(fc.get('name') or '')
                t_args = fc.get('args') if isinstance(fc.get('args'), dict) else {}
                tool_out = execute_tool(sid, t_name, t_args, lang=lang, mailbox=mailbox)
                if isinstance(tool_out.get('ui'), dict):
                    merged_ui.update(tool_out['ui'])
                fn_responses.append({
                    'functionResponse': {
                        'name': t_name,
                        'response': {'result': tool_out.get('result')},
                    }
                })
            work_turns.append({'role': 'user', 'parts': fn_responses})
    except Exception as exc:
        logging.warning('converse_turn failed (%s): %s', type(exc).__name__, str(exc)[:160])

    return public_api.answer(sid, text, '', lang, mailbox, async_otp=True)


def synthesize_tts(text: str, *, lang: str = 'en', timeout: float = 6.0) -> bytes | None:
    """Synthesize natural WAV audio using Gemini 3.8 Flash-Lite TTS (REST, zero extra deps)."""
    key = os.getenv('GEMINI_API_KEY', '').strip()
    clean = str(text or '').strip()
    if not key or not clean:
        return None
    model = os.getenv('GEMINI_TTS_MODEL', DEFAULT_TTS_MODEL).strip() or DEFAULT_TTS_MODEL
    voice = os.getenv('GEMINI_LIVE_VOICE', DEFAULT_VOICE).strip() or DEFAULT_VOICE
    style = (
        'warm, calm, clear hospital receptionist speaking naturally in Hindi/Hinglish'
        if lang in ('hi', 'hinglish') else
        'warm, calm, clear Indian English hospital receptionist speaking naturally and concisely'
    )
    body = {
        'model': model,
        'store': False,
        'input': [{
            'type': 'user_input',
            'content': [{
                'type': 'text',
                'text': clean[:600],
                'annotations': [{'type': 'speech_metadata', 'style': style}],
            }],
        }],
        'response_format': {'type': 'audio'},
        'generation_config': {
            'speech_config': [{'voice': voice}],
        },
    }
    try:
        resp = requests.post(
            f'{BASE_URL}/interactions',
            headers={'x-goog-api-key': key, 'Content-Type': 'application/json'},
            json=body,
            timeout=timeout,
        )
        if resp.status_code != 200:
            logging.warning('TTS HTTP %s (%s): %s', resp.status_code, model, resp.text[:160])
            return None
        data = resp.json()
        audio_b64 = None
        for step in reversed(data.get('steps') or []):
            if step.get('type') != 'model_output':
                continue
            for item in reversed(step.get('content') or []):
                if item.get('type') == 'audio' and item.get('data'):
                    audio_b64 = item['data']
                    break
            if audio_b64:
                break
        if not audio_b64:
            return None
        return base64.b64decode(audio_b64)
    except Exception as exc:
        logging.warning('TTS failed (%s): %s', type(exc).__name__, str(exc)[:140])
        return None


def cache_audio(wav_bytes: bytes) -> str:
    """Store a WAV clip in memory briefly so Twilio <Play> can fetch it."""
    now = time.monotonic()
    clip_id = secrets.token_urlsafe(12)
    with _AUDIO_LOCK:
        for k in [k for k, (exp, _) in _AUDIO_CACHE.items() if exp <= now]:
            _AUDIO_CACHE.pop(k, None)
        if len(_AUDIO_CACHE) >= _MAX_AUDIO_CLIPS:
            oldest = sorted(_AUDIO_CACHE.items(), key=lambda item: item[1][0])
            for k, _ in oldest[:len(_AUDIO_CACHE) - _MAX_AUDIO_CLIPS + 1]:
                _AUDIO_CACHE.pop(k, None)
        _AUDIO_CACHE[clip_id] = (now + _AUDIO_TTL, wav_bytes)
    return clip_id


def get_audio(clip_id: str) -> bytes | None:
    now = time.monotonic()
    with _AUDIO_LOCK:
        entry = _AUDIO_CACHE.get(clip_id)
        if not entry or entry[0] <= now:
            _AUDIO_CACHE.pop(clip_id, None)
            return None
        return entry[1]
