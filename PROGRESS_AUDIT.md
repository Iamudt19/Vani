# PROGRESS_AUDIT.md — Vani AI Hospital Receptionist

> Audit updated: 2026-12-12  
> Role: Senior Engineer Inspection, Remediation, Interruption Hardening & E2E Verification

---

## 1. Initial Broken-Path Reproduction (Before Fixes)

### Commands & Observed Failures
1. **Root module check**:
   - `python -c "import importlib.util; print({m: importlib.util.find_spec(m) is not None for m in ['contracts','server.db','server.tools','server.agent.orchestrator','server.safety','server.knowledge']})"`
   - Result: `{'contracts': False, 'server.db': False, 'server.tools': False, 'server.agent.orchestrator': False, 'server.safety': False, 'server.knowledge': False}`
2. **Broken booking + payment webhook check**:
   - `POST /webhooks/razorpay` → **`404 Not Found`**.
   - Booking utterance returned static stub filler (`"One moment please."`) with zero DB lookup, verification, atomic hold, or checkout.
3. **Broken Thursday-to-Friday interruption & handoff reproduction**:
   - `"Book Dr. Sharma Thursday at 10 AM"` matched `13 Dec` (Sunday) because DB lacked weekday-aware slots.
   - Interrupting with `"Wait, Friday"` matched `_NO_RE` and returned `"Okay, I didn't proceed with that. Which slot or service would you prefer instead?"` instead of querying Friday and reading back a fresh confirmation.
   - `handoffs` lacked `ringing` / `staff_accepted` / `no_answer` accountability and promised an `"urgent callback"` on unanswered urgent transfers.
   - AI disclosure blocked `ws_call`'s `receive()` loop before caller interruptions could be read, and audio chunks lacked `response_id` gating.

---

## 2. Implemented Fixes & Architecture

- **Shared Contracts (`/contracts`)**: `contracts/__init__.py`, `contracts/interfaces.py`, `contracts/events.py`.
- **Root Safety & Knowledge Adapters (`/server/safety`, `/server/knowledge`)**: Wraps Aman's deterministic `<1 ms` safety checker (`Aman/server/safety/`) and BM25 medical-guarded retriever (`Aman/server/knowledge/`).
- **Authoritative SQLite DB & Migrations (`/server/db`)**:
  - `migrations/001_init.sql` & `migrations/002_judge_and_handoff.sql` (`UNIQUE` partial indexes `idx_holds_active_resource` and `idx_appointments_confirmed_slot` preventing double-booking).
  - `seed.py`: Multi-hospital (`hosp_main`, `hosp_north`), upcoming Thursday & Friday slots, AI-bookable vs restricted (`icu`/`nicu`/`isolation`) beds, active `admission_orders`, and synthetic patients.
  - `repository.py`: `BEGIN IMMEDIATE` transactions, cross-patient/cross-hospital isolation, weekday filtering, `get_recovery_state` across dropped calls, `judge_timeline`, and accountable handoff lifecycle (`ringing` → `staff_accepted` | `no_answer`).
- **Narrowly Scoped Authorized Tools (`/server/tools`)**:
  - `registry.py`: Strict tool whitelist deriving `hospital_id`, `patient_id`, `verified`, `staff_role` from authenticated `sessions` DB row only (no SQL, no model-supplied IDs/roles, no OTP in transcripts/LLM).
  - `payments.py`: HMAC-SHA256 verification on raw webhook body, `webhook_events` deduplication, out-of-order protection, late-hold reconciliation + sandbox refund, and active-call-only proactive delivery with SMS notification fallback.
  - `escalation.py`: Accountable handoff (`ringing` → `staff_accepted` | `no_answer`) with policy queue & owner (`urgent_triage_escalation` / `triage_charge_nurse`, never promising routine callback for urgent cases).
  - `hold_worker.py`: Background hold-expiry loop.
- **Bilingual Receptionist Agent (`/server/agent/orchestrator.py`)**:
  - AI disclosure, Hinglish/Hindi/English language mirroring, 1-question-at-a-time turns, truthful weekday-specific updates (`"I'm checking Friday's slots."`), explicit read-back confirmation invalidated on any correction, `"I paid"` voice rejection, outage honesty, and reconnect recovery.
- **Interruptible Voice Pipeline & Staging Judge UI (`/server/voice`, `/web/call`)**:
  - `pipeline.py` & `app.py`: Non-blocking AI disclosure, `response_id` + `turn_gen` gating, caller-speaking proactive queue, `interruption_stop_ms` / `ms_to_first_audio` / `time_to_useful_result_ms` metrics, `GET /api/judge/proof/{session_id}`, `GET/POST /checkout/{order_id}`, `POST /webhooks/payment`.
  - `web/call/`: `InstantFlushAudioPlayer` with `cancelledResponseIds` stale-chunk drop, `MicVadStreamer` 3-frame barge-in debounce, out-of-band OTP keypad + checkout link buttons, and **Staging Judge Proof** panel (`STAGING ONLY · SCHEDULING ADAPTER: SIMULATED`).

---

## 3. Verified Test Outputs & Staging Measurements

1. **Full Pytest Regression + Judge Journey + 8 Real-Audio Staging Calls + 20-Turn Benchmark**:
   - Command: `python -u -m pytest tests/test_voice_interruption_and_judge.py tests/test_e2e_hospital.py server/voice/tests/test_voice_pipeline.py -v -s`
   - Result: **`16 passed, 41 warnings in 44.96s`** (exit code `0`)
   - Staging 8-call local WebSocket audio summary:
     `[STAGING 8-CALL AUDIO SUMMARY] calls=8 cutoff_p50=2.19ms first_audio_p50=319.79ms useful_p50=63.56ms`
     *(Note: Measured over local WebSocket transport in zero-key sandbox mode; live Deepgram/Cartesia/LLM RTT is not included.)*
2. **Frontend Production Build (`/web/call`)**:
   - Command: `cd web/call && npm run build`
   - Result: `tsc -b && vite build` → `✓ 32 modules transformed. ✓ built in 4.41s` (exit code `0`).
3. **Aman Safety & Knowledge Unit Tests + Eval**:
   - `cd Aman && python -m unittest discover -s server/eval/tests -v` → **`Ran 10 tests in 0.271s — OK`**
   - `cd Aman && python -m server.eval.run_all` → **`65/65 passed (100.0%), safety_p95=0.027ms`**

---

## 4. Workflow Readiness Classification

| Workflow | Status | Evidence |
|---|---|---|
| Appointment availability, read-back, hold, & reschedule | **local only** | Verified against local SQLite sandbox + `TestClient` WS |
| Interruption (`"Thursday"` → `"Wait, Friday"`), stale-lookup cancel, `response_id` gating | **local only** | Verified in `test_judge_journey` & 8-call local WS staging test |
| Payment webhook HMAC, dedup, out-of-order, late refund reconciliation | **local only** | Verified with sandbox HMAC secret + `/checkout/{order_id}/pay` |
| Out-of-band OTP keypad & secure link verification | **local only** | Verified locally via mock SMS/phone panel |
| Bed availability, stale-feed warning, admission-order & ICU guardrails | **local only** | Verified against local SQLite bed table |
| Accountable staff handoff (`ringing` / `staff_accepted` / `no_answer`) | **local only** | Verified with async probe mocks (`nurse_anita` & `None`) |
| Deterministic safety red-flag gate & grounded hospital KB | **local only** | 10/10 unit tests + 65/65 eval scenarios (`safety_p95=0.027ms`) |
| Production deployment / external HMS / live payments | **NOT approved for production** | Missing live provider keys, Postgres/Supabase, and hospital sign-off |

---

## 5. Missing Integrations & Production Approvals (Action Required)

1. **Managed Postgres / Supabase**: Swap SQLite connection in `server/db/repository.py` to Postgres/Supabase (`DATABASE_URL`), and run `001_init.sql` + `002_judge_and_handoff.sql` against staging/prod DB.
2. **Real Voice & LLM Provider Keys**: Set `USE_MOCK_PROVIDERS=false`, `DEEPGRAM_API_KEY`, `CARTESIA_API_KEY` (or `ELEVENLABS_API_KEY`), and `GROQ_API_KEY` / `OPENAI_API_KEY` (plus real-audio p50/p95 re-benchmark over live PSTN/WebRTC).
3. **Live Payment Gateway**: Configure production `PAYMENT_WEBHOOK_SECRET` and Razorpay/Stripe API integration in `server/tools/payments.py` (with automated refund API call replacing `refunded_sandbox`).
4. **Live SMS / Telephony / HMS Adapters**: Connect Twilio/Exotel SMS & SIP/WebRTC trunking, real HMS/EHR slot/bed/admission APIs, and staff SIP/dashboard accept-reject webhook.
5. **Compliance & Clinical Sign-off**: Legal/HIPAA/DPDP review, PII encryption-at-rest, TLS termination (`wss://` / `https://`), and hospital medical-director approval of safety scripts and triage routing queues.

---

## 6. Semantic NLU, Conversational Understanding & Mic-Audio Parity Remediation

### Root Cause Breakdown (Reproduced Failure Sources)
1. **Understanding & Scripted State-Machine Ordering (`server/agent/orchestrator.py`)**:
   - The orchestrator previously checked hardcoded keyword lists and forced the next linear form prompt (e.g., asking for a 10-digit mobile number instead of answering `"How much does it cost?"`, treating `"No, I don't want to cancel."` as a KB fallback, returning new-booking slots for `"I already have an appointment. Can you move it?"`, and ignoring `"Wait, I didn't say that."`).
2. **Hospital Seed & Slot Query Coverage (`server/db/seed.py`, `server/db/repository.py`, `server/tools/registry.py`)**:
   - `hosp_main` lacked `doc_rao` (`Dr. Rao`), evening time-window filtering (`time_window="evening"`), Friday/Saturday slots for `Dr. Rao`, and a `get_consultation_fees` / `get_doctor_fees` tool path.
3. **Browser Mic Capture & Interruption Blocking (`web/call/src/hooks/useVoiceCall.ts`, `web/call/src/audio/micVad.ts`)**:
   - `onSpeechStart` and `recog.onresult` both returned early whenever `window.speechSynthesis.speaking` was true, blocking caller voice barge-in and dropping spoken transcripts while TTS was playing.
4. **Pipecat Audio-vs-Text VAD Flush Ordering (`server/voice/pipeline.py`, `server/voice/providers/mock_providers.py`)**:
   - Streaming PCM16 frames queued `InputAudioRawFrame` via Pipecat's `PipelineTask`, while `VoiceSession.mark_vad_speech_end()` flushed STT immediately outside the pipeline FIFO before queued audio frames drained. Queuing `UserStoppedSpeakingFrame` behind `InputAudioRawFrame` in `VoiceSession` aligns the audio and text paths cleanly.

### Verified Post-Edit Commands & Results
- **All Pytest Suites (Semantic NLU + Audio Parity + Interruption/Judge + E2E + Voice Benchmark)**:
  - Command: `python -u -m pytest tests/test_semantic_nlu_and_audio_parity.py tests/test_voice_interruption_and_judge.py tests/test_e2e_hospital.py server/voice/tests/test_voice_pipeline.py -v`
  - Result: **`23 passed, 57 warnings in 39.06s`** (exit code `0`).
- **Frontend Production Build (`/web/call`)**:
  - Command: `cd web/call; npm run build`
  - Result: `tsc -b && vite build` → `✓ 32 modules transformed. ✓ built in 729ms` (exit code `0`).
- **Aman Safety & Knowledge Unit Tests**:
  - Command: `cd Aman; python -m unittest discover -s server/eval/tests -v`
  - Result: **`Ran 10 tests in 0.177s — OK`** (exit code `0`).
