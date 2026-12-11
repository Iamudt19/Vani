-- 001_init.sql: Authoritative hospital reception schema (SQLite & Postgres-portable core)

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hospitals (
    hospital_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    payment_mode TEXT NOT NULL CHECK (payment_mode IN ('deposit', 'full', 'none')),
    deposit_amount_inr INTEGER NOT NULL DEFAULT 500,
    currency TEXT NOT NULL DEFAULT 'INR'
);

CREATE TABLE IF NOT EXISTS patients (
    patient_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    full_name TEXT NOT NULL,
    phone_hash TEXT NOT NULL,
    phone_masked TEXT NOT NULL,
    dob TEXT NOT NULL,
    preferred_lang TEXT NOT NULL DEFAULT 'en',
    verified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (hospital_id, phone_hash)
);

CREATE TABLE IF NOT EXISTS doctors (
    doctor_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    name TEXT NOT NULL,
    department TEXT NOT NULL,
    fee_inr INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS slots (
    slot_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    doctor_id TEXT NOT NULL REFERENCES doctors(doctor_id),
    starts_at_iso TEXT NOT NULL,
    ends_at_iso TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('available', 'held', 'booked')),
    fee_inr INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS beds (
    bed_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    ward_type TEXT NOT NULL CHECK (ward_type IN ('general', 'semi_private', 'private', 'icu', 'nicu', 'isolation')),
    bed_label TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('available', 'reserved', 'occupied', 'maintenance')),
    fee_inr INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admission_orders (
    order_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    patient_id TEXT NOT NULL REFERENCES patients(patient_id),
    ward_type TEXT NOT NULL,
    doctor_id TEXT NOT NULL REFERENCES doctors(doctor_id),
    status TEXT NOT NULL CHECK (status IN ('active', 'fulfilled', 'cancelled')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS holds (
    hold_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    session_id TEXT NOT NULL,
    patient_id TEXT NOT NULL REFERENCES patients(patient_id),
    resource_type TEXT NOT NULL CHECK (resource_type IN ('appointment', 'bed')),
    resource_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('held', 'confirmed', 'expired', 'released', 'overridden', 'reconcile_required')),
    expires_at TEXT NOT NULL,
    amount_inr INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    created_at TEXT NOT NULL
);

-- Concurrency safety: only ONE active hold per resource at a time
CREATE UNIQUE INDEX IF NOT EXISTS idx_holds_active_resource
    ON holds(resource_type, resource_id)
    WHERE status = 'held';

CREATE TABLE IF NOT EXISTS appointments (
    appointment_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    patient_id TEXT NOT NULL REFERENCES patients(patient_id),
    doctor_id TEXT NOT NULL REFERENCES doctors(doctor_id),
    slot_id TEXT NOT NULL REFERENCES slots(slot_id),
    hold_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('confirmed', 'rescheduled', 'cancelled')),
    amount_inr INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Concurrency safety: only ONE confirmed appointment per slot
CREATE UNIQUE INDEX IF NOT EXISTS idx_appointments_confirmed_slot
    ON appointments(slot_id)
    WHERE status = 'confirmed';

CREATE TABLE IF NOT EXISTS payments (
    payment_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    session_id TEXT NOT NULL,
    hold_id TEXT NOT NULL REFERENCES holds(hold_id),
    order_id TEXT NOT NULL UNIQUE,
    amount_inr INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    status TEXT NOT NULL CHECK (status IN ('link_sent', 'paid', 'failed', 'refund_pending', 'refunded')),
    provider_ref TEXT,
    checkout_url TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS webhook_events (
    provider_event_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    received_at TEXT NOT NULL,
    outcome TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reconciliation_cases (
    case_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    session_id TEXT NOT NULL,
    hold_id TEXT NOT NULL,
    payment_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    refund_status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    caller_role TEXT NOT NULL DEFAULT 'public' CHECK (caller_role IN ('public', 'patient', 'staff')),
    patient_id TEXT,
    staff_id TEXT,
    staff_role TEXT,
    verified INTEGER NOT NULL DEFAULT 0,
    auth_method TEXT,
    state TEXT NOT NULL DEFAULT 'GREETING',
    lang TEXT NOT NULL DEFAULT 'en',
    collected_json TEXT NOT NULL DEFAULT '{}',
    pending_action_json TEXT NOT NULL DEFAULT '{}',
    stashed_json TEXT NOT NULL DEFAULT '[]',
    active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS verification_challenges (
    challenge_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    patient_id TEXT NOT NULL REFERENCES patients(patient_id),
    code_hash TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    expires_at TEXT NOT NULL,
    consumed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS handoffs (
    handoff_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    session_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    urgency TEXT NOT NULL,
    summary TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'connected', 'unanswered', 'resolved')),
    staff_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    notif_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    session_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    recipient_masked TEXT NOT NULL,
    message TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    session_id TEXT NOT NULL,
    hospital_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail_masked TEXT NOT NULL
);
