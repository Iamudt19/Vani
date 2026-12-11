# System Architecture — Cassette Labs PS-01

## End-to-End Voice, Safety, Orchestration, Tools & Escalation Flow

```mermaid
flowchart LR
    Caller["Caller Audio (PSTN / WebRTC)"] --> VAD["Voice Pipeline - Endpointing & Streaming STT (Udit)"]
    VAD -->|"Partial & Final Transcript"| SafetyGate["Deterministic Safety Check (<20 ms, Pure Rules, Aman)"]

    SafetyGate -->|"Red Flag Matched (Bypass LLM)"| PreCachedTTS["Pre-Approved Fixed TTS Script + 108/Staff Alert"]
    SafetyGate -->|"Safe / No Red Flag"| Orchestrator["Agent Orchestrator & State Machine (Piyush)"]

    Orchestrator -->|"Non-blocking async check"| AmbiguousLLM["Ambiguous Symptom Classifier (Aman)"]
    AmbiguousLLM -->|"Ambiguous distress"| Escalate["escalate_to_staff + HandoffPacket"]

    Orchestrator -->|"Hospital Info Query"| KB["Grounded Knowledge Search (Approved Data Only, Aman)"]
    KB -->|"Below Threshold / Clinical Advice"| FallbackHuman["Say 'I don't know' + Offer Human"]
    KB -->|"source_id + confidence"| Orchestrator

    Orchestrator -->|"Booking / Bed / Reschedule / Cancel"| Tools["Hospital Tools & Hold Manager (Piyush)"]
    Tools --> DB["Patient, Slot, Hold & Audit Store (Piyush)"]
    Tools -->|"Payment Link Webhook Paid"| ProactiveVoice["voice.say_proactive Mid-Call Confirmation (Udit)"]

    Orchestrator -->|"Always-Available 'Talk to a person' / ICU Policy"| Escalate
    Escalate --> HandoffStore["HandoffPacket Store (Masked PII + Last 5 Turns)"]

    PreCachedTTS --> CallerOut["Streaming TTS Audio <= 1.2s (Udit)"]
    Orchestrator -->|"Filler / Tool Wait / Speech"| CallerOut

    SafetyGate -->|"turn_metrics / audit"| WSEventBus["WebSocket Event Bus (session_id, ts, seq)"]
    Orchestrator -->|"transcript / state_change / tool_call"| WSEventBus
    Tools -->|"hold_update / payment_event"| WSEventBus
    Escalate -->|"escalation / audit"| WSEventBus

    WSEventBus --> Dashboard["Live Staff & Triage Dashboard (Aman) + Latency Panel (Udit)"]
    Dashboard -->|"Staff Bed Override / Simulate Payment / Ack"| Tools
```

## Ownership Boundaries
- **Voice & Latency (`/server/voice`, `/web/call`, Latency Panel)** — Udit
- **Agent, Tools & DB (`/server/agent`, `/server/tools`, `/server/db`)** — Piyush
- **Safety, Knowledge, Dashboard & Eval (`/server/safety`, `/server/knowledge`, `/web/dashboard`, `/server/eval`)** — Aman
- **Shared Contracts (`/contracts`)** — Agreed schema across all three teammates
