# 3-Minute Live Demo Script — Cassette Labs PS-01

**Setup**: Split screen — Left: `/web/call` voice interface; Right: `/web/dashboard` (showing live call list, transcript, masked fields, hold countdown, latency panel, and escalation alerts).

---

## 0:00 – 0:20 | Hook & Architecture Framing
- **Say**: *"Hospitals drop calls when patients need fast answers, beds, or urgent help. Cassette Receptionist answers in under 1.2 seconds, books and collects payment on the same call, and uses a deterministic <20 ms safety gate that never touches the LLM for emergencies."*
- **Point out**: Latency panel (`ms_to_first_audio`) and masked PII in extracted fields.

## 0:20 – 1:15 | Journey 1: New-Patient Registration + Bed/Appointment + Same-Call Payment
1. **Caller**: *"Hi, I'm Aarav Kulkarni, phone 9876543210, DOB 1992-05-12. I need to book a Semi-Private bed for today."*
2. **Observe on Dashboard**:
   - Phone/DOB appear masked (`******3210`, `**/**/1992`).
   - `hold_update` appears with `resource_type="bed"`, `status="held"`, and live ticking countdown timer.
   - `payment_event` shows `link_sent`.
3. **Failure Demo A — Incomplete Info + Topic Change**:
   - Before paying, **Caller** interrupts: *"Wait, what are the visiting hours for wards?"*
   - **Observe**: Grounded answer cites `[Source: kb_visiting_hours_en]`, then resumes booking context without losing the hold!
4. **Click "Simulate payment success"** on Dashboard (or live webhook fires):
   - **Observe**: `voice.say_proactive` speaks confirmation mid-call; hold flips from `held` -> `confirmed`; **Staff override bed** button becomes active for bed coordinator control; `audit` log records the action.

## 1:15 – 1:55 | Journey 2: Returning-Patient Rescheduling in Hindi-English + Tool Timeout
1. **Caller**: *"Namaste, meri Dr. Sharma ki appointment kal subah 11 baje shift karni hai."*
2. **Observe**:
   - Agent responds immediately with a Hinglish filler (`"Ek second..."` -> `ms_to_first_audio < 1.2s`), looks up booking, confirms `11:00 AM`, updates dashboard state.
3. **Failure Demo B — Tool Timeout / Unknown FAQ**:
   - **Caller**: *"Do you offer robotic hair transplant packages?"* -> Agent refuses from general knowledge, says *"I don't know"* and offers a human.
   - (If simulating tool timeout) -> Agent plays `tool_wait` filler (never silent), falls back gracefully, and offers immediate reception staff connection.

## 1:55 – 2:40 | Journey 3: Urgent Symptom -> Deterministic Safety Escalation
1. **Negation Quick Check**: **Caller** says *"No chest pain, just checking pharmacy hours"* -> **does NOT false-escalate**, answers `kb_pharmacy_policy_en`.
2. **Real Emergency**: **Caller** says *"Mere papa ko abhi seene mein dard aur saans lene mein dikkat ho rahi hai."*
3. **Observe on Dashboard**:
   - `safety.check` matches `chest_pain` in `< 2 ms` (`path="safety"`, `llm_ttft_ms=0`).
   - Pre-approved 108 script plays immediately.
   - Red **Emergency Escalation Alert** pops on dashboard with full `HandoffPacket`: urgency `emergency`, reason, masked `collected_fields`, and `last_5_turns`.
   - Operator clicks **Acknowledge Handoff** -> recorded in append-only audit log.

## 2:40 – 3:00 | Close with Eval Proof
- Show `python -m server.eval.run_all` output (`eval_report.md`): **65/65 scenarios passing, 100% emergency red-flag recall, 0 grounding failures, 0 PII leaks, p95 safety latency < 1 ms**.
