"""Tamper-proof HMAC-SHA256 Check-In QR Pass for CarePlus Hospital.

- Zero extra database collection: encodes reference + expiry signed with
  VANI_SESSION_SECRET.
- One-shot transactional redemption marks beds Reserved -> Admitted (occupying
  the bed & creating the inpatient row) and appointments/labs/trips
  Confirmed -> Arrived.
- Re-scanning an already checked-in pass returns a safe idempotent message.
"""
import base64
import hashlib
import hmac
import io
import os
import re
import time

import qrcode
import qrcode.image.svg

import booking
import care

_REF_RE = re.compile(r'^(?:VAN-\d+|LAB-\d+|TRIP-\d+|A\d+)$')


def _secret() -> bytes:
    val = os.getenv('VANI_SESSION_SECRET', '').strip()
    if val:
        return val.encode('utf-8')
    # Offline / local SQLite fallback (stable per process).
    import public_api
    return public_api.secret()


def issue_token(ref: str, expires_at: int | None = None) -> str:
    clean = str(ref or '').strip().upper()
    if not _REF_RE.fullmatch(clean):
        raise ValueError('Invalid booking reference.')
    exp = int(expires_at if expires_at else time.time() + 14 * 86400)
    raw = f'{clean}:{exp}'.encode('ascii')
    b64 = base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')
    sig = hmac.new(_secret(), raw, hashlib.sha256).hexdigest()[:20]
    return f'{b64}.{sig}'


def verify_token(token: str) -> str | None:
    if not isinstance(token, str) or '.' not in token or len(token) > 120:
        return None
    b64, sig = token.rsplit('.', 1)
    if not re.fullmatch(r'[A-Za-z0-9_-]+', b64) or not re.fullmatch(r'[a-f0-9]{20}', sig):
        return None
    padded = b64 + '=' * (-len(b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode('ascii'))
        text = raw.decode('ascii')
        ref, exp_s = text.rsplit(':', 1)
        exp = int(exp_s)
    except Exception:
        return None
    expected = hmac.new(_secret(), raw, hashlib.sha256).hexdigest()[:20]
    if not hmac.compare_digest(sig, expected):
        return None
    if exp < int(time.time()) or not _REF_RE.fullmatch(ref):
        return None
    return ref


def base_origin() -> str:
    return os.getenv('VANI_ALLOWED_ORIGINS', 'https://vani-sepia-five.vercel.app').split(',')[0].strip().rstrip('/')


def checkin_url(token: str) -> str:
    return f'{base_origin()}/?checkin={token}'


def qr_svg(url: str) -> bytes:
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue()


def qr_png(url: str) -> bytes | None:
    """Return PNG bytes for embedding inline inside confirmation emails, or None if Pillow is unavailable."""
    try:
        img = qrcode.make(url, border=2)
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        return buf.getvalue()
    except Exception:
        return None


def pass_info(ref: str, expires_at: int | None = None) -> dict:
    tok = issue_token(ref, expires_at)
    return {
        'checkinToken': tok,
        'checkinUrl': checkin_url(tok),
        'checkinQrUrl': f'/api/checkin/qr?token={tok}',
    }


def redeem(token_or_ref: str, *, allow_raw_ref: bool = False) -> dict:
    """Validate token (or staff-entered raw ref) and atomically check the patient in."""
    val = str(token_or_ref or '').strip()
    ref = verify_token(val)
    if not ref and allow_raw_ref and _REF_RE.fullmatch(val.upper()):
        ref = val.upper()
    if not ref:
        return {'ok': False, 'error': 'Invalid or expired check-in pass.'}

    def tx(c):
        if ref.startswith('VAN-'):
            row = c.select('bookings', ['status', 'bed', 'patient', 'age', 'arrival'], {'id': ref}).fetchone()
            if not row:
                return {'ok': False, 'error': f'{ref} not found.'}
            status, bed, patient, age, arrival = row
            if status == 'Admitted':
                return {'ok': True, 'already': True, 'reference': ref, 'patient': patient,
                        'resource': bed, 'status': status, 'message': f'{ref} ({patient}) is already checked in at {bed}.'}
            if status == 'Pending approval':
                return {'ok': False, 'reference': ref, 'status': status, 'error': f'{ref} is awaiting staff approval before check-in.'}
            if status != 'Reserved':
                return {'ok': False, 'reference': ref, 'status': status, 'error': f'{ref} cannot be checked in (status: {status}).'}
            if not c.update('beds', {'status': 'Occupied'}, {'$and': [{'id': {'$eq': bed}}, {'status': {'$eq': 'Vacant'}}]}).rowcount:
                return {'ok': False, 'reference': ref, 'status': status, 'error': f'Bed {bed} is not vacant. Check cleaning/occupancy.'}
            c.insert('patients', {'id': 'P-' + ref, 'name': patient, 'age': age, 'bed': bed}, ignore=True)
            c.update('bookings', {'status': 'Admitted'}, {'id': ref})
            return {'ok': True, 'already': False, 'reference': ref, 'patient': patient,
                    'resource': bed, 'status': 'Admitted', 'message': f'✅ {ref} · {patient} checked in and admitted to {bed}.'}

        if ref.startswith('LAB-'):
            row = c.select('labs', ['status', 'test', 'patient'], {'id': ref}).fetchone()
            if not row:
                return {'ok': False, 'error': f'{ref} not found.'}
            status, test, patient = row
            if status == 'Arrived':
                return {'ok': True, 'already': True, 'reference': ref, 'patient': patient,
                        'resource': test, 'status': status, 'message': f'{ref} ({patient}) already arrived for {test}.'}
            if status != 'Confirmed':
                return {'ok': False, 'reference': ref, 'status': status, 'error': f'{ref} cannot be checked in (status: {status}).'}
            c.update('labs', {'status': 'Arrived'}, {'id': ref})
            return {'ok': True, 'already': False, 'reference': ref, 'patient': patient,
                    'resource': test, 'status': 'Arrived', 'message': f'✅ {ref} · {patient} checked in for {test}.'}

        if ref.startswith('TRIP-'):
            row = c.select('trips', ['status', 'vehicle', 'patient'], {'id': ref}).fetchone()
            if not row:
                return {'ok': False, 'error': f'{ref} not found.'}
            status, vehicle, patient = row
            if status == 'Arrived':
                return {'ok': True, 'already': True, 'reference': ref, 'patient': patient,
                        'resource': vehicle, 'status': status, 'message': f'{ref} ({patient}) already checked in for {vehicle}.'}
            if status != 'Confirmed':
                return {'ok': False, 'reference': ref, 'status': status, 'error': f'{ref} cannot be checked in (status: {status}).'}
            c.update('trips', {'status': 'Arrived'}, {'id': ref})
            return {'ok': True, 'already': False, 'reference': ref, 'patient': patient,
                    'resource': vehicle, 'status': 'Arrived', 'message': f'✅ {ref} · {patient} checked in for ambulance {vehicle}.'}

        row = c.select('appointments', ['status', 'doctor', 'patient'], {'id': ref}).fetchone()
        if not row:
            return {'ok': False, 'error': f'{ref} not found.'}
        status, doc_id, patient = row
        doc = c.select('doctors', ['name'], {'id': doc_id}).fetchone()
        label = ('Dr. ' + doc[0]) if doc else doc_id
        if status == 'Arrived':
            return {'ok': True, 'already': True, 'reference': ref, 'patient': patient,
                    'resource': label, 'status': status, 'message': f'{ref} ({patient}) already checked in for {label}.'}
        if status != 'Confirmed':
            return {'ok': False, 'reference': ref, 'status': status, 'error': f'{ref} cannot be checked in (status: {status}).'}
        c.update('appointments', {'status': 'Arrived'}, {'id': ref})
        return {'ok': True, 'already': False, 'reference': ref, 'patient': patient,
                'resource': label, 'status': 'Arrived', 'message': f'✅ {ref} · {patient} checked in for {label}.'}

    return care.transact(tx)
