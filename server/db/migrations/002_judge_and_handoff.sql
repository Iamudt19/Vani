-- 002_judge_and_handoff.sql: Accountable handoff lifecycle, announced_at tracking, and judge proof timeline

ALTER TABLE appointments ADD COLUMN announced_at TEXT;
ALTER TABLE reconciliation_cases ADD COLUMN announced_at TEXT;

DROP TABLE IF EXISTS handoffs;
CREATE TABLE handoffs (
    handoff_id TEXT PRIMARY KEY,
    hospital_id TEXT NOT NULL REFERENCES hospitals(hospital_id),
    session_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    urgency TEXT NOT NULL,
    summary TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ringing', 'staff_accepted', 'no_answer', 'resolved')),
    queue TEXT NOT NULL DEFAULT 'urgent_triage_escalation',
    assigned_owner TEXT NOT NULL DEFAULT 'triage_charge_nurse',
    staff_id TEXT,
    caller_notified_text TEXT NOT NULL DEFAULT '',
    ring_started_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS judge_timeline (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    hospital_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    patient_id TEXT,
    stage TEXT NOT NULL,
    detail_json TEXT NOT NULL
);
