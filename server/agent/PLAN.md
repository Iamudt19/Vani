# Piyush Backend Plan (`/server/db`, `/server/tools`, `/server/agent`)

> Owner: Piyush (`agent/backend`)  
> Rule: Do not edit `/server/voice`, `/server/safety`, `/server/knowledge`, `/server/eval`, or `/web/*`. Propose `/contracts` updates via PR agreed with Udit & Aman.

---

## 0. Current Consumed-Interface Stubs (Ready Now)

Created strictly inside `/server/agent/stubs/` so `/server/agent`, `/server/tools`, and `/server/db` can develop and run end-to-end with zero external dependencies until `/contracts` is merged via PR:

- [contracts.py](file:///Users/piyushraj/Desktop/Vani/server/agent/stubs/contracts.py): `RedFlagResult`, `KnowledgeResult`, `AgentChunk`, `HandoffPacket`, `EventEnvelope`, and `Protocol` definitions for `SafetyService`, `KnowledgeService`, `VoiceService`, `EventBus`, `AgentService`.
- [safety_stub.py](file:///Users/piyushraj/Desktop/Vani/server/agent/stubs/safety_stub.py): `MockSafetyService.check(text, lang)` (<20 ms rule stub).
- [knowledge_stub.py](file:///Users/piyushraj/Desktop/Vani/server/agent/stubs/knowledge_stub.py): `MockKnowledgeService.search(query, lang)` (approved hospital FAQ stub).
- [voice_stub.py](file:///Users/piyushraj/Desktop/Vani/server/agent/stubs/voice_stub.py): `MockVoiceService.say_proactive(session_id, text)` (records proactive mid-call prompts).
- [events_stub.py](file:///Users/piyushraj/Desktop/Vani/server/agent/stubs/events_stub.py): `MockEventBus.emit(session_id, event_type, payload)` with per-session monotonic `seq` and timestamps.

---

## 1. Proposed Directory Layout

```text
/server/db/
  __init__.py
  config.py          # HospitalConfig (payment_mode: deposit|full|none, amounts, hold_ttl_sec) & env settings
  schema.sql         # Postgres / Supabase DDL
  sqlite_schema.sql  # SQLite-compatible DDL for local/zero-key runs
  models.py          # Typed dataclasses/Pydantic models for all 13 tables
  repository.py      # Async Repository interface + SQLiteRepo (local/in-memory) + PostgresRepo (Supabase)
  seed.py            # Deterministic seed data (doctors, depts, slots, wards, beds, patients, orders, Rx)
  masking.py         # PII masking helpers (phone, DOB, patient/gov IDs) for logs & events

/server/tools/
  __init__.py
  schemas.py         # Published JSON tool schemas (OpenAI/Gemini function-calling format) + I/O models
  guardrails.py      # Enforces session.verified == true, bed admission-order & ward rules, retry/timeout wrapper
  registry.py        # Tool dispatcher with latency/failure fault-injection env toggles & masked tool_call events
  availability.py    # check_doctor_availability, check_bed_availability
  booking.py         # hold_slot, hold_bed (TTL 12m), reschedule_appointment, cancel_appointment
  pharmacy.py        # check_pharmacy (stock/refill status only; no medical advice)
  verification.py    # register_patient, verify_dob, send_otp (mock SMS), verify_otp (max 3 attempts)
  payments.py        # create_payment_link (Razorpay TEST + mock), email/mock-WhatsApp dispatch, webhook + simulate endpoint
  escalation.py      # escalate_to_staff -> HandoffPacket + escalation event
  hold_worker.py     # Async background worker releasing expired unpaid holds & emitting hold_update
  mock_tools.py      # Lightweight mock facade for Aman's eval & Udit's pipeline before full wiring

/server/agent/
  __init__.py
  stubs/             # Consumed interface stubs (safety, knowledge, voice, events)
  state_machine.py   # Explicit persisted FSM + stashed-task stack for topic changes
  fast_path.py       # Deterministic <50ms handlers (greetings, human handoff, OTP/confirm templates, safety bypass)
  llm_client.py      # Small/fast LLM provider interface + MockLLMClient (no keys required) + real provider adapter
  context.py         # Short state-scoped system prompt builder & post-verification parallel prefetch
  orchestrator.py    # agent.handle_turn(session_id, text, lang) -> AsyncIterator[AgentChunk]
  api.py             # FastAPI router mounting payment webhook, simulate-payment, mock phone SMS/WhatsApp viewer
```

---

## 2. Build Plan by Component

### Step A — Publish First (C1 Prerequisite for Udit & Aman)
1. **Tool Schemas & Mock Facade (`/server/tools/schemas.py`, `/server/tools/mock_tools.py`)**
   - Export JSON-Schema definitions and typed request/response contracts for:
     - `check_doctor_availability(department, doctor_name, date, time_window)`
     - `hold_slot(session_id, slot_id)`
     - `hold_bed(session_id, bed_id)`
     - `create_payment_link(session_id, hold_id, resource_type)`
     - `reschedule_appointment(session_id, appointment_id, new_slot_id)`
     - `cancel_appointment(session_id, appointment_id, reason)`
     - `check_bed_availability(ward_type, date)`
     - `check_pharmacy(session_id, prescription_id, medication_name)`
     - `escalate_to_staff(session_id, reason, urgency, summary, collected_fields)`
2. **DB Schema & Seed Data (`/server/db/schema.sql`, `/server/db/seed.py`)**
   - Tables: `patients`, `doctors`, `departments`, `slots`, `wards`, `beds`, `admission_orders`, `prescriptions`, `appointments`, `holds`, `payments`, `sessions`, `audit_log`.
   - `holds`, `appointments`, and `payments` share `resource_type IN ('slot', 'bed')` and `resource_id`.
   - Seed dataset includes:
     - Departments: Cardiology, General Medicine, Pediatrics, Orthopedics.
     - Doctors & open `slots` across today/tomorrow/next 3 days.
     - Wards & `beds`: `general`, `semi_private`, `private` (AI-bookable) and `icu`, `nicu`, `isolation` (human-only).
     - Returning patients (e.g. Rajesh Sharma for Journey 2 Hindi-English reschedule, Priya Nair with a valid `admission_orders` record for Journey 1 bed booking, Amit Verma without an admission order for guardrail negative testing).
     - Prescriptions with stock/refill statuses (`ready`, `refill_pending`, `out_of_stock`).
   - Dual backend behind `DatabaseRepo`: in-memory/SQLite default (no keys needed) + Postgres/Supabase adapter.

### Step B — Persisted State Machine & Verification (`/server/agent/state_machine.py`, `/server/tools/verification.py`)
1. **FSM States & Code-Enforced Transitions**
   - States: `GREETING`, `IDENTIFY`, `VERIFY_DOB`, `VERIFY_OTP`, `INTENT`, `AVAILABILITY`, `BOOK`, `RESCHEDULE`, `CANCEL`, `BED_INFO`, `PHARMACY`, `FAQ`, `SLOT_SELECT`, `HELD`, `PAYMENT_PENDING`, `CONFIRMED`, `FOLLOWUP`, `ESCALATED`.
   - `ESCALATED` reachable from every state.
   - Transitions validated in a code transition table (`ALLOWED_TRANSITIONS`); invalid transitions rejected regardless of LLM output.
   - Every transition persists to `sessions` table and emits `state_change{from, to, reason}`.
   - **Topic Change Stack**: if caller switches topic mid-flow (e.g., asks OPD hours while in `SLOT_SELECT`), current `(state, draft_payload)` is pushed onto `session.stashed_tasks`, FAQ/new topic executes, and agent offers to resume (*"Shall I continue with your booking?"*).
2. **Verification & Tool-Layer Lock**
   - Returning patient: `IDENTIFY` (phone or patient lookup) -> `VERIFY_DOB` -> `VERIFY_OTP` (6-digit mock SMS pushed to caller phone panel; agent NEVER speaks OTP).
   - New patient (Journey 1): `IDENTIFY` -> collects `full_name`, `phone`, `dob`, `preferred_lang` -> creates patient record (`verified=False`) -> `VERIFY_OTP` -> sets `session.verified = True`.
   - Max 3 failed DOB attempts or 3 failed OTP attempts -> automatic `ESCALATED` with `HandoffPacket`.
   - Tool-layer decorator/guard `@require_verified` on all patient-data tools (`reschedule_appointment`, `cancel_appointment`, `check_pharmacy`, `hold_slot`, `hold_bed`, `create_payment_link`, patient record lookups) — refuses execution if `session.verified != True` and emits `audit`.

### Step C — Tools, Bed Guardrails, Payments & Hold Expiry (`/server/tools/*`)
1. **Bed Guardrails (Enforced in Code)**
   - `hold_bed` / bed `BOOK` refuses unless:
     1. `session.verified == True`
     2. Patient has an active `admission_orders` / planned procedure record on file.
     3. Request is NOT urgent/emergency (urgent/emergency admission requests immediately call `escalate_to_staff` and never book).
     4. Target ward type is in `{"general", "semi_private", "private"}` (`icu`, `nicu`, `isolation` return human-only denial and escalate).
   - On bed confirmation: emit `audit` event + staff alert event (`audit{actor:"system", action:"bed_confirmed_staff_alert", ...}`) that dashboard can override.
2. **Payment Flow & Webhook (`/server/tools/payments.py`)**
   - `HospitalConfig` reads `payment_mode` (`deposit` | `full` | `none`), `deposit_amount_inr`, `full_slot_fee_inr`, `full_bed_deposit_inr`, and `hold_ttl_seconds` (default `720` / 12 min) from config/env.
   - `create_payment_link`: creates Razorpay TEST payment link (or local mock link when `RAZORPAY_MODE=mock`), dispatches confirmation via email stub + mock WhatsApp log, moves `HELD -> PAYMENT_PENDING`.
   - If `payment_mode == "none"`: bypasses `PAYMENT_PENDING` and runs the confirmation transaction directly.
   - `POST /webhooks/razorpay`: verifies HMAC signature (`X-Razorpay-Signature`), runs atomic DB transaction (`holds.status = 'confirmed'`, creates/confirms `appointments` or marks `beds.status = 'occupied'`, moves session `PAYMENT_PENDING -> CONFIRMED`), emits `payment_event{status:"captured"}`, emits `hold_update`, and invokes `await voice.say_proactive(session_id, "Payment received, your appointment/bed is confirmed for ...")`.
   - `POST /webhooks/simulate-payment`: calls the **exact same** `confirm_payment_transaction()` handler for reliable demo fallback.
3. **Hold-Expiry Background Worker (`/server/tools/hold_worker.py`)**
   - Periodic async loop checks `holds` where `status = 'held'` and `expires_at <= now()`, atomically releases slot/bed back to `available`, sets hold status to `expired`, and emits `hold_update{hold_id, resource_type, expires_at, status:"expired"}`.
4. **Fault Injection & Failure Handling (`/server/tools/registry.py`)**
   - Env flags (`TOOL_SIMULATE_TIMEOUT`, `TOOL_SIMULATE_ERROR`) allow per-tool simulated timeout/error for reliability demos.
   - On tool timeout: agent yields `"filler"` chunk, performs **one retry**, and if still failing offers human escalation.
   - On incomplete caller data (e.g., missing DOB): asks once clearly, never guesses.

### Step D — Agent Orchestration & Latency (`/server/agent/orchestrator.py`)
1. **Per-Turn Execution Pipeline (`handle_turn(session_id, text, lang)`)**
   - Step 1: Run `await safety.check(text, lang)` (<20 ms). If `matched`, bypass LLM completely, transition to `ESCALATED`, emit `escalation`, yield `AgentChunk(kind="final", ...)`.
   - Step 2: Check deterministic `fast_path` (greetings, explicit human-transfer request, simple acks/confirmations, OTP entry when in `VERIFY_OTP`) -> <50 ms, zero LLM cost.
   - Step 3: Post-verification prefetch: as soon as `VERIFY_OTP` succeeds, fire `asyncio.gather(repo.get_patient, repo.get_upcoming_appointments, repo.get_candidate_slots)` into `session.memory` so subsequent turns avoid serial DB round-trips.
   - Step 4: LLM turn with short state-scoped prompt (only current state, verified flag, stashed task notice, and active fields).
   - Step 5: Stream `AgentChunk`s (`"filler"` before any tool expected >300 ms, `"tool_wait"` if needed, `"speech"` chunks as sentences arrive, `"final"` at turn completion).
   - Step 6: Bilingual EN/HI response matching caller's language mix (`lang` = `"en"`, `"hi"`, `"hinglish"`).

---

## 3. Proposed `/contracts` Additions (PR for Udit & Aman)

Once approved, we will open/agree on a PR in `/contracts` containing:
- `interfaces.py`: `RedFlagResult`, `KnowledgeResult`, `AgentChunk`, `HandoffPacket`, `SafetyService`, `KnowledgeService`, `VoiceService`, `AgentService`.
- `events.py`: `EventEnvelope` and schemas for all 8 dashboard WebSocket events (`transcript`, `state_change`, `tool_call`, `escalation`, `audit`, `hold_update`, `payment_event`, `turn_metrics`).
- `tool_schemas.py`: Published JSON schemas for Piyush's tools so Aman's `/server/eval` can assert tool calls.

---

## 4. Verification Plan & Done Criteria

1. **Unit & Integration Tests (runnable offline with zero API keys)**:
   - Consumed stubs smoke test (`SafetyService`, `KnowledgeService`, `VoiceService`, `EventBus`).
   - Tool-layer security test: all patient-data tools reject calls when `session.verified == False`.
   - State-machine guard test: invalid state transitions raise/block; topic stash & resume works.
   - Bed guardrail tests: missing admission order blocked, ICU/NICU/isolation blocked, urgent request escalated, confirmed bed emits `audit` + staff alert.
   - Journey 1 (Appointment & Bed): new patient -> register -> OTP -> check availability -> hold -> payment link -> webhook AND simulate button -> `CONFIRMED` + `voice.say_proactive`.
   - Journey 2 (Hindi-English Reschedule): returning patient -> DOB + OTP -> prefetch -> reschedule -> `CONFIRMED`.
   - Journey 3 (Urgent Symptom): safety match bypasses LLM -> `ESCALATED` + `HandoffPacket`.
   - Hold expiry worker test: unpaid hold past TTL transitions to `expired`, frees resource, emits `hold_update`.
   - Failure test: simulated timeout triggers `"filler"`, 1 retry, then human escalation offer.

---

## 5. Questions / Decisions Needed Before Building

1. **New-patient verification (Journey 1)**: For a brand-new caller with no prior record, `VERIFY_DOB` cannot match an existing DOB in DB. Confirm that `IDENTIFY` collects `name + phone + dob`, creates a provisional unverified patient record, and verifies via `VERIFY_OTP` before setting `session.verified = True`.
2. **`/contracts` PR timing**: Should I publish `/server/tools/schemas.py` and `/server/db/seed.py` first inside my folders while proposing `/contracts` in a PR, or initialize `/contracts` now for Udit & Aman to review?
3. **LLM / DB defaults**: Confirm `SQLite` (local file or `:memory:`) + `MockLLMClient` as default (`MOCK_MODE=true`) with optional Gemini/OpenAI & Supabase Postgres adapters via `.env`.
