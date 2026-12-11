# Aman's Ownership Plan — Cassette Labs PS-01 (CodeRed'26)

**Owned folders** (strict boundary — do not edit Udit's or Piyush's folders):
- `/server/safety` — deterministic red-flag detection (`<20 ms`, pure rules) + safe non-diagnostic scripts
- `/server/knowledge` — approved hospital knowledge base & offline-first search (`KnowledgeResult | None`)
- `/server/eval` — automated safety, knowledge, privacy/masking, latency, and E2E journey evaluation harness + C4 eval report
- `/web/dashboard` — live operations & triage dashboard consuming WebSocket events and embedding Udit's Latency Panel component

**Shared contracts note**: Proposed changes or additions to `/contracts` will be raised as a PR agreed with Udit and Piyush before editing `/contracts`.

---

## 1. `/server/safety` Plan

### Responsibilities
- Implement `safety.check(text: str, lang: str) -> RedFlagResult` as an `async` function backed by pure deterministic rules (`<20 ms` p99, target `<5 ms`).
- **Never** call an LLM inside `safety.check`.
- Support English (`en`), Hindi Devanagari (`hi`), and code-mixed Hindi-English / Hinglish (`hi-en`, `hinglish`, or auto-detected regardless of `lang` tag).
- Provide both:
  - Real rule engine (`server/safety/checker.py` + `rules.json`)
  - Mock implementation (`server/safety/mock.py`) so Udit and Piyush can run without importing full rule tables.

### Planned Modules
- `server/safety/__init__.py` — exports `check`, `mock_check`, `get_safety_response_text`
- `server/safety/rules.json` — curated, versioned emergency & urgent symptom patterns across categories:
  - `cardiac_respiratory` (`emergency`): chest pain/pressure, `seene mein dard`, difficulty breathing, `saans lene mein dikkat`, choking, blue lips
  - `neurological_stroke` (`emergency`): sudden weakness/numbness, slurred speech, facial droop, `behoshi` / unconscious, seizure / `daura`
  - `severe_bleeding_trauma` (`emergency`): uncontrolled bleeding, `bahut khoon`, severe burn, major accident, head injury
  - `anaphylaxis_poisoning` (`emergency`): throat swelling, severe allergic reaction, poisoning / overdose
  - `obstetric_pediatric_urgent` (`urgent` / `emergency` by severity): pregnancy bleeding, high infant fever, severe abdominal pain
  - `self_harm_crisis` (`emergency`): suicidal ideation / self-harm phrases (EN + HI/Hinglish)
  - `urgent_triage` (`urgent`): high persistent fever, acute chest/abdo discomfort without red-flag emergency markers, post-op wound infection signs -> fast human nurse callback
- `server/safety/normalizer.py` — lowercase, Unicode NFC, punctuation stripping, Hinglish phonetic/spelling variants (`seene`/`sine`, `dard`/`pain`, `saans`/`sans`), negation window check (e.g., `"no chest pain"` / `"seene mein dard nahi hai"` does not false-trigger when unambiguous).
- `server/safety/responses.py` — `response_key` -> approved non-diagnostic EN / HI-EN voice scripts (e.g. instruct caller to call 108/112 or go to ER immediately while flagging staff; zero diagnosis or treatment advice).
- `server/safety/mock.py` — deterministic mock implementing the exact `safety.check` signature.

### Design Guardrails
- No diagnosis, no medication/dosage advice.
- Latency budget assertion in unit tests (`p99 < 20 ms` across 1,000+ inputs).

---

## 2. `/server/knowledge` Plan

### Responsibilities
- Implement `knowledge.search(query: str, lang: str) -> KnowledgeResult | None` (`async`).
- Answer **only** from approved hospital data; return `None` if query is outside approved data or asks for medical diagnosis / treatment / prescription advice.
- Provide both real offline-capable search and `mock.py` so the system runs with zero API keys.

### Planned Modules
- `server/knowledge/__init__.py` — exports `search`, `mock_search`
- `server/knowledge/data/approved_kb.json` — curated hospital facts with explicit `source_id`s, EN + Hinglish/HI variants:
  - `kb_opd_hours`: OPD & registration desk timings
  - `kb_departments`: Cardiology, Orthopedics, General Medicine, Pediatrics, Gynecology, Diagnostics (doctor availability overview, no medical advice)
  - `kb_bed_tariffs`: General ward, Semi-private, Private, ICU deposit & bed booking flow (`resource_type="bed"`)
  - `kb_registration_docs`: ID proof, phone number, DOB requirements for new patients
  - `kb_reschedule_policy`: Returning patient rescheduling/cancellation rules & hold expiry
  - `kb_payments`: UPI / card / payment link on-call flow & refund timeline
  - `kb_location_visiting`: Hospital address, emergency gate, visiting hours, parking
- `server/knowledge/medical_filter.py` — deterministic guard that detects clinical advice / diagnosis / dosage requests (e.g., `"which tablet"`, `"do I have dengue"`, `"kya dawa lu"`) and returns `None` immediately so the agent never improvises medical advice.
- `server/knowledge/retriever.py` — fast local BM25 + bilingual synonym/keyword scorer (`<25 ms`, no external API key needed; optional embedding reranker behind provider interface via `.env`).
- `server/knowledge/mock.py` — deterministic mock returning canned `KnowledgeResult`s for common queries and `None` for unknowns.

---

## 3. `/server/eval` Plan

### Responsibilities
- Automated verification suite across all 4 checkpoints (C1–C4), consuming Piyush's `agent.handle_turn` + `escalate_to_staff`, Udit's `voice.say_proactive`, Aman's `safety.check` + `knowledge.search`, and event streams defined in `/contracts`.
- Runs cleanly in mock mode (no external API keys) and live mode.

### Planned Modules
- `server/eval/stubs/` — consumer stubs for `contracts`, `agent.handle_turn`, `voice.say_proactive`, and `escalate_to_staff` (written now for C1 readiness).
- `server/eval/datasets/` — labeled test sets:
  - `safety_cases.json`: Emergency, Urgent, Benign, Negation, Hinglish/Hindi edge cases
  - `knowledge_cases.json`: Approved FAQ queries (EN + Hinglish) + Medical-advice refusal cases
  - `journey_scripts.json`: Journey 1 (new patient + appointment/bed + payment), Journey 2 (Hinglish reschedule), Journey 3 (urgent symptom -> escalation)
- `server/eval/runners/` —
  - `eval_safety.py`: recall, false-positive rate, p50/p95/p99 latency (`<20 ms` gate)
  - `eval_knowledge.py`: hit rate, `source_id` accuracy, zero medical-advice leakage
  - `eval_privacy.py`: regex/entropy scanner asserting phone numbers, DOBs, and IDs are masked in all logs & WS events
  - `eval_journeys.py`: C1 `"hello"`, Journey 1 (`resource_type="appointment"` and `"bed"` + proactive payment speech), Journey 2 (Hinglish), Journey 3 (safety bypass + `HandoffPacket` with `last_5_turns`)
  - `eval_latency.py`: aggregates `turn_metrics` comparing `mode="optimized"` vs `mode="naive"` against `<= 1200 ms` `ms_to_first_audio` target
- `server/eval/run_all.py` — CLI entrypoint producing `eval_report.json` and `eval_report.md` (for Checkpoint C4).

---

## 4. `/web/dashboard` Plan

### Responsibilities
- Real-time hospital reception & triage dashboard receiving JSON events over WebSocket (`session_id`, `ts`, `seq`).
- Embeds Udit's Latency Panel component in a dedicated slot (using a stub component until Udit's PR lands).
- Includes a built-in Mock Event Stream mode (with replay for Journeys 1–3) so `/web/dashboard` runs standalone with no backend.

### Planned Modules (Vite + React + TypeScript)
- `web/dashboard/src/stubs/eventsStub.ts` — TypeScript definitions for all 8 `EVENTS` + mock WS event stream simulator
- `web/dashboard/src/stubs/LatencyPanelStub.tsx` — placeholder for Udit's latency panel consuming `turn_metrics[]`
- `web/dashboard/src/hooks/useEventStream.ts` — WebSocket client with auto-reconnect, `seq` ordering/dedup, session switcher, and live/mock toggle
- `web/dashboard/src/components/`:
  - `SessionHeader.tsx` — active session selector, current FSM state (`state_change`), connection status, mock-demo launcher
  - `TranscriptFeed.tsx` — live caller/AI transcript (`transcript`, partial vs final, masked PII display)
  - `BookingPaymentPanel.tsx` — active holds (`hold_update` with live expiry countdown for appointment/bed) + `payment_event` timeline
  - `EscalationPanel.tsx` — urgent/emergency alerts (`escalation` with `urgency`, `reason`, `summary`, masked `collected_fields`, `last_5_turns`)
  - `ToolAuditDrawer.tsx` — `tool_call` latencies & ok/error status + `audit` trail (`detail_masked`)
  - Latency slot rendering Udit's `LatencyPanel` component (`turn_metrics`)

---

## 5. Questions / Contract Alignment to Confirm with Udit & Piyush (for `/contracts` PR)
1. **WS Event Envelope**: Should every WebSocket JSON frame use `{ "type": "<event_name>", "session_id": "...", "ts": "...", "seq": 1, "data": { ... } }` or flat fields `{ "event": "...", "session_id": "...", "ts": "...", "seq": 1, ...payload }`? (Stubs currently support both / normalize on ingest.)
2. **`RedFlagResult.response_key`**: Agree on canonical keys (e.g. `emergency_er_108`, `urgent_nurse_callback`, `crisis_helpline`, `none`) so `agent` and `voice` can resolve pre-cached TTS audio clips for `<1.2s` fast-path.
3. **`HandoffPacket` fields**: Confirm exact field names shared between `escalate_to_staff` return type and `escalation` WS event (`session_id`, `handoff_id`, `reason`, `urgency`, `summary`, `collected_fields`, `last_5_turns`, `created_at`).
4. **Udit's Latency Panel export**: Confirm component name & props (proposed: `LatencyPanel({ metrics, currentTurn }: { metrics: TurnMetricsEvent[]; currentTurn?: TurnMetricsEvent })`).
5. **`lang` codes**: Confirm canonical values (`"en"`, `"hi"`, `"hi-en"`).

---

## 6. Checkpoint Execution Order
- **C1**: Agree `/contracts`, wire consumer stubs, pass mock `"hello"` E2E + dashboard renders mock stream.
- **C2**: Real `safety.check` (EN), real `knowledge.search` (Journey 1 FAQ), dashboard booking/hold/payment panels live, safety + privacy evals running.
- **C3**: Hinglish rules & KB coverage (Journey 2), full deterministic escalation & `HandoffPacket` UI + eval (Journey 3), integrate Udit's `LatencyPanel`.
- **C4**: Full eval suite run (`eval_report.md`), latency comparison report, docs, and demo rehearsal.
