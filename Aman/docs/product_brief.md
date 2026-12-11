# Product Brief — Cassette Hospital Voice-First AI Receptionist (PS-01)

## 1. Problem & Target User
Hospital front desks drop calls during peak OPD hours, force patients to repeat details across transfers, and separate appointment/bed booking from deposit payment.
- **Primary Callers**: Patients and family attendants calling in English, Hindi, or code-mixed Hinglish to register, book OPD slots or beds, reschedule, check prep/pharmacy/report policies, or seek urgent help.
- **Primary Staff Users**: Receptionists, bed coordinators, and triage nurses monitoring the live WebSocket operations dashboard.

## 2. Core Workflow & USP
1. **Never Goes Silent (~1.2s First Audio)**: Streaming endpointing, pre-cached fast-path responses, and natural conversational fillers (`filler` / `tool_wait` chunks) keep caller wait perceived under 1.2s per turn.
2. **Book & Pay on the Same Call**: Supports both `resource_type="appointment"` and `resource_type="bed"` with timed holds (`hold_update`), sends an instant UPI/card link, and announces confirmation mid-call via `voice.say_proactive` as soon as the payment webhook fires.
3. **Deterministic Safety Bypass (<20 ms)**: Every partial and final transcript runs through pure-rule `safety.check` before the LLM. Red flags immediately bypass the LLM, play a fixed 108/emergency script, and push a masked `HandoffPacket` (with `last_5_turns`) to the triage dashboard.
4. **Strict Grounding**: Hospital answers come strictly from approved KB entries (`source_id` + confidence); unknown or clinical-advice queries return `None` so the agent says *"I don't know"* and offers a human.

## 3. Deployment Model
- **Local / Hackathon Demo Mode (`MOCK_MODE=true`)**: Runs 100% offline with zero API keys via interface mocks (`safety`, `knowledge`, `agent`, `voice`) and dashboard mock stream + simulated payment webhook.
- **Live Cloud / Hybrid Hospital Mode (`MOCK_MODE=false`)**: Pluggable STT/LLM/TTS providers, Razorpay/UPI payment webhook, FastAPI WebSocket event bus, and React/Tailwind reception console.

## 4. Path to Production
1. **Clinical & Linguistic Sign-Off**: Native Hindi/regional clinical team validates `docs/hindi_lexicon_review.md` and `approved_kb.json`.
2. **HIS / ABDM / FHIR Integration**: Replace `/server/tools` & `/server/db` adapters with live Hospital Information System slot/bed inventory and ABHA ID verification.
3. **Compliance & Security (DPDP / HIPAA)**: Encrypt call recordings at rest, retain masked audit logs, enforce RBAC & SSO on `/web/dashboard`, and keep PII masking (`mask_dict`) at the event bus boundary.
4. **Continuous Eval Gate**: Run `python -m server.eval.run_all` in CI requiring **100% emergency red-flag recall**, **0 grounding failures**, **0 PII leaks**, and **p95 first-audio ≤ 1200 ms**.
