"""Gemini Live 1 (v1beta Live Interactions WebRTC) session minting & DB tool bridge.

Uses direct REST calls via ``requests`` (zero extra Python deps on Render):
- ``POST /v1beta/interactions`` with ``model="gemini-live-1"`` and ``store=False``
- ``POST /v1beta/interactions/{id}/auth_tokens`` to mint an ephemeral client token

``GEMINI_API_KEY`` never leaves the server. All doctors, schedules, fees, beds,
lab rates, bookings, OTP checks, and payment links come strictly from Vani's
deterministic database tools.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
from typing import Any

import requests

import booking
import care
import public_api
import services
import symptom_match

BASE_URL = 'https://generativelanguage.googleapis.com/v1beta'
DEFAULT_MODEL = 'gemini-live-1'
DEFAULT_VOICE = 'Fola'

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


def _system_instruction(lang: str = 'en') -> str:
    lang_note = (
        'Speak naturally in English (Indian English friendly). Switch smoothly to Hindi or Hinglish if the caller does.'
        if lang == 'en' else
        'Speak naturally in warm, clear Hindi or Hinglish matching the caller.'
    )
    return (
        'You are Vani, the warm, empathetic, concise AI voice receptionist for CarePlus Hospital in Patna, Bihar.\n'
        f'{lang_note}\n\n'
        'STRICT RULES (never break these):\n'
        '1. Keep spoken replies SHORT (1 to 3 concise sentences) like a real helpful hospital receptionist.\n'
        '2. NEVER diagnose diseases, prescribe medicines, or invent doctors, schedules, fees, bed counts, lab prices, or booking IDs.\n'
        '3. If the caller mentions ANY emergency symptom (chest pain, trouble breathing, severe bleeding, fainting/unconsciousness, stroke signs, or self-harm), IMMEDIATELY call emergency_guidance and calmly tell them to call 108 or go to CarePlus Hospital\'s 24-hour Emergency desk right away.\n'
        '4. For symptoms (stomach pain, leg pain, hand pain, fever, headache, etc.): briefly empathize, mention you cannot diagnose, call find_doctors, and recommend ONLY ONE doctor at a time with their schedule and fee. Ask: "Are you okay with Dr. <name>, or would you prefer another doctor or day?" If they say no or ask for someone else, call find_doctors again with exclude_names containing the declined doctor.\n'
        '5. If the caller gives a day or time (like "Monday at 2 PM" or "Monday at 14"), call find_doctors with weekday and hour to find a doctor of that specialty who is actually working then — never list all doctors in the hospital.\n'
        '6. When the caller says hello or ok hello mid-conversation, DO NOT restart or repeat the welcome greeting. Briefly confirm you are listening and continue from where you left off.\n'
        '7. When booking an appointment: ask for patient full name, age, 10-digit mobile number, and email address together in ONE go (accept them in any order!). Repeat the email carefully when confirming, allow changing just ONE field (e.g., age, email, name, or time) without restarting, and always pass booking steps/details/OTP/confirmations through hospital_booking_turn so bookings, OTP verification, Razorpay payment links, and confirmation emails happen in the real database.\n'
        '8. For hospital timings, lab prices, bed availability, or general info, call hospital_info.\n'
        '9. Start by warmly greeting the caller: "Hello, this is CarePlus Hospital in Patna. How can I help you today?"'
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
            'thinking_level': 'low',  # Must be lowercase on Live Interactions
            'speech_config': [{'voice': voice, 'language': speech_lang}],
        },
    }
    resp = requests.post(f'{BASE_URL}/interactions', headers=headers, json=create_body, timeout=15)
    if resp.status_code != 200:
        logging.warning('Gemini Live create failed HTTP %s: %s', resp.status_code, resp.text[:240])
        raise RuntimeError(f'Gemini Live session creation failed (HTTP {resp.status_code}).')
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
        if not pool:
            pool = symptom_match.doctors_for_specialty(docs, 'general')
            fallback_gp = bool(pool)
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
            after = booking.stamp()
            if pref_day:
                day = care.date_for(pref_day.lower())
                if day:
                    after = max(after, services.epoch(str(day), '00:00') - 1)
            slots = []
            cursor = after
            for _ in range(4):
                nxt = services.next_slot(c, d, cursor)
                if not nxt:
                    break
                slots.append(services.when(nxt))
                cursor = nxt
        return {
            'result': {
                'found': True,
                'doctor': _doc_dict(doc),
                'open_slots_ist': slots,
            },
        }

    if name == 'hospital_info':
        question = str(args.get('question') or '').strip()
        res = care.answer(question, readonly=True, public=True)
        return {'result': {'answer': res.get('reply', ''), 'topic': res.get('topic', '')}}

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
