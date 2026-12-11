-- Postgres / Supabase schema for Vani (/server/db)

CREATE TABLE IF NOT EXISTS departments (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    floor TEXT NOT NULL DEFAULT '1st Floor',
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS doctors (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    department_id TEXT NOT NULL REFERENCES departments(id),
    specialization TEXT NOT NULL,
    consultation_fee_inr INTEGER NOT NULL DEFAULT 800,
    languages_json JSONB NOT NULL DEFAULT '["en","hi"]'::jsonb
);

CREATE TABLE IF NOT EXISTS patients (
    id TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    phone TEXT NOT NULL UNIQUE,
    dob TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    preferred_lang TEXT NOT NULL DEFAULT 'en',
    mrn TEXT NOT NULL DEFAULT '',
    is_new_registration BOOLEAN NOT NULL DEFAULT FALSE,
    created_at DOUBLE PRECISION NOT NULL DEFAULT EXTRACT(EPOCH FROM NOW())
);

CREATE TABLE IF NOT EXISTS slots (
    id TEXT PRIMARY KEY,
    doctor_id TEXT NOT NULL REFERENCES doctors(id),
    department_id TEXT NOT NULL REFERENCES departments(id),
    slot_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'available' CHECK (status IN ('available', 'held', 'booked'))
);

CREATE TABLE IF NOT EXISTS wards (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    ward_type TEXT NOT NULL CHECK (ward_type IN ('general', 'semi_private', 'private', 'icu', 'nicu', 'isolation')),
    floor TEXT NOT NULL DEFAULT '2nd Floor',
    daily_rate_inr INTEGER NOT NULL DEFAULT 4000,
    human_only BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS beds (
    id TEXT PRIMARY KEY,
    ward_id TEXT NOT NULL REFERENCES wards(id),
    bed_number TEXT NOT NULL,
    ward_type TEXT NOT NULL CHECK (ward_type IN ('general', 'semi_private', 'private', 'icu', 'nicu', 'isolation')),
    status TEXT NOT NULL DEFAULT 'available' CHECK (status IN ('available', 'held', 'occupied'))
);

CREATE TABLE IF NOT EXISTS admission_orders (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients(id),
    doctor_id TEXT NOT NULL REFERENCES doctors(id),
    procedure_name TEXT NOT NULL,
    recommended_ward_type TEXT NOT NULL,
    urgency TEXT NOT NULL DEFAULT 'planned' CHECK (urgency IN ('planned', 'urgent', 'emergency')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'used', 'cancelled')),
    created_at DOUBLE PRECISION NOT NULL DEFAULT EXTRACT(EPOCH FROM NOW())
);

CREATE TABLE IF NOT EXISTS prescriptions (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients(id),
    doctor_id TEXT NOT NULL REFERENCES doctors(id),
    medication_name TEXT NOT NULL,
    refill_status TEXT NOT NULL CHECK (refill_status IN ('ready', 'refill_pending', 'out_of_stock')),
    refills_remaining INTEGER NOT NULL DEFAULT 0,
    pharmacy_note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS appointments (
    id TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients(id),
    resource_type TEXT NOT NULL CHECK (resource_type IN ('slot', 'bed')),
    resource_id TEXT NOT NULL,
    doctor_id TEXT,
    department_id TEXT,
    scheduled_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'rescheduled', 'cancelled')),
    notes TEXT NOT NULL DEFAULT '',
    created_at DOUBLE PRECISION NOT NULL DEFAULT EXTRACT(EPOCH FROM NOW()),
    updated_at DOUBLE PRECISION NOT NULL DEFAULT EXTRACT(EPOCH FROM NOW())
);

CREATE TABLE IF NOT EXISTS holds (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    patient_id TEXT NOT NULL REFERENCES patients(id),
    resource_type TEXT NOT NULL CHECK (resource_type IN ('slot', 'bed')),
    resource_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'held' CHECK (status IN ('held', 'confirmed', 'expired', 'cancelled', 'overridden')),
    expires_at DOUBLE PRECISION NOT NULL,
    created_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id TEXT PRIMARY KEY,
    hold_id TEXT NOT NULL REFERENCES holds(id),
    session_id TEXT NOT NULL,
    patient_id TEXT NOT NULL REFERENCES patients(id),
    resource_type TEXT NOT NULL CHECK (resource_type IN ('slot', 'bed')),
    amount_inr INTEGER NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('deposit', 'full', 'none')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'paid', 'failed')),
    payment_link_id TEXT NOT NULL DEFAULT '',
    payment_link_url TEXT NOT NULL DEFAULT '',
    provider_payment_id TEXT NOT NULL DEFAULT '',
    created_at DOUBLE PRECISION NOT NULL,
    paid_at DOUBLE PRECISION
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    lang TEXT NOT NULL DEFAULT 'en',
    patient_id TEXT,
    verified BOOLEAN NOT NULL DEFAULT FALSE,
    dob_attempts INTEGER NOT NULL DEFAULT 0,
    otp_attempts INTEGER NOT NULL DEFAULT 0,
    pending_otp TEXT,
    otp_expires_at DOUBLE PRECISION,
    active_hold_id TEXT,
    collected_fields_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    stashed_tasks_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    turns_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at DOUBLE PRECISION NOT NULL DEFAULT EXTRACT(EPOCH FROM NOW())
);

CREATE TABLE IF NOT EXISTS audit_log (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail_masked TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL DEFAULT EXTRACT(EPOCH FROM NOW())
);

CREATE TABLE IF NOT EXISTS mock_messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    recipient_masked TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL DEFAULT EXTRACT(EPOCH FROM NOW())
);
