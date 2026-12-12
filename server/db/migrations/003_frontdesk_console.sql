-- 003_frontdesk_console.sql: Department-routed handoffs, Frontdesk console board, hospital directory & clinic rules

ALTER TABLE handoffs ADD COLUMN department_queue TEXT NOT NULL DEFAULT 'triage_nurse_line';
ALTER TABLE handoffs ADD COLUMN board_status TEXT NOT NULL DEFAULT 'needs_review';
ALTER TABLE handoffs ADD COLUMN note TEXT NOT NULL DEFAULT '';

ALTER TABLE doctors ADD COLUMN floor TEXT NOT NULL DEFAULT 'Ground Floor';
ALTER TABLE doctors ADD COLUMN clinic_days TEXT NOT NULL DEFAULT 'Monday to Saturday';

CREATE TABLE IF NOT EXISTS hospital_departments (
    dept_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    name TEXT NOT NULL,
    floor TEXT NOT NULL,
    hours TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hospital_services (
    service_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    name TEXT NOT NULL,
    fee_inr INTEGER NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS nurses (
    nurse_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    name TEXT NOT NULL,
    department TEXT NOT NULL,
    shift TEXT NOT NULL,
    hours TEXT NOT NULL
);
