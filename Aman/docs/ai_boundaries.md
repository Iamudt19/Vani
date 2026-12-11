# AI Boundary Matrix — LLM vs Deterministic Rules vs Human Oversight

Cassette Labs PS-01 strictly separates probabilistic language generation from deterministic safety, policy, and clinical boundaries.

| Capability | Deterministic Rules | Grounded Retrieval / Tools | LLM Usage | Human Oversight |
| --- | --- | --- | --- | --- |
| **Emergency Red-Flag Triage** (chest pain, breathing difficulty, severe bleeding, unconsciousness, stroke, suicidal ideation in EN/HI/Hinglish) | **Primary & Exclusive** (`safety.check`, `<20 ms`, pure rules, runs on every partial + final transcript) | None | **Bypassed completely** (`path="safety"`) | Mandatory immediate escalation (`HandoffPacket` + dashboard alert + 108 script) |
| **Ambiguous Symptom Detection** (e.g., prolonged dizziness, vague severe discomfort) | Routine-intent exclusion | None | **Non-blocking secondary classifier** (bounded timeout, never delays fast path) | Triggers gentle triage-nurse handoff (`urgent`) |
| **Medical Diagnosis, Prescription & Dosage Advice** | **Hard blocked** (`medical_guard.py`) | Blocked from KB | **Forbidden** — refuses and offers qualified staff | Redirects caller to triage nurse / doctor |
| **Hospital FAQs, Timings, Prep, Billing, Pharmacy & Policies** | Confidence threshold gate (`>= 0.35`) | **Primary** (`knowledge.search` over approved JSON docs with `source_id`) | Optional phrasing only; if `None`, must say *"I don't know"* | Offers human reception transfer on `None` |
| **New-Patient Registration, Appointment & Bed Holds** | Schema validation, hold TTL (`10 min`), ICU admission-order gate | **Primary** (`create_hold`, `register_patient`, `reschedule`, `cancel`) | Slot extraction & natural EN/Hinglish dialogue | Staff override button for confirmed beds; ICU requests routed to admission coordinator |
| **Same-Call Payment Confirmation** | Webhook signature/status check | Payment link + webhook listener | None | Reception/billing dashboard visibility + manual simulation/reconciliation |
| **PII Masking & Audit Logging** | **Exclusive** (`mask_dict`, `mask_text` on phones/DOBs/IDs/OTPs) | Enforced before all logs & WS events | Never emits raw unmasked PII in events | Append-only audit log reviewed by compliance/ops |
| **Caller Requests a Human ("Talk to a person")** | **Exclusive** (`detect_human_request` in EN/HI/Hinglish) | `escalate_to_staff` | **Bypassed** | Immediate handoff packet pushed to live dashboard |
