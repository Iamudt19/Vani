/**
 * Consumer stubs for the WebSocket EVENTS contract consumed by /web/dashboard.
 * Replace or import directly from /contracts once shared TS contracts are merged.
 */

export interface EventEnvelope<TType extends string = string, TPayload = Record<string, unknown>> {
  type: TType;
  session_id: string;
  ts: string;
  seq: number;
  payload: TPayload;
}

export interface TranscriptPayload {
  role: "caller" | "agent" | "system";
  text: string;
  partial: boolean;
}

export interface StateChangePayload {
  from: string;
  to: string;
  reason: string;
  collected_fields?: Record<string, unknown>;
}

export interface ToolCallPayload {
  name: string;
  args_masked: Record<string, unknown>;
  result_masked: Record<string, unknown>;
  ms: number;
  ok: boolean;
}

export interface EscalationPayload {
  handoff_id?: string;
  reason: string;
  urgency: "emergency" | "urgent" | "normal";
  summary: string;
  collected_fields: Record<string, unknown>;
  last_5_turns: Array<{ role: string; text: string }>;
}

export interface AuditPayload {
  actor: string;
  action: string;
  detail_masked: string;
}

export interface HoldUpdatePayload {
  hold_id: string;
  resource_type: "appointment" | "bed";
  expires_at: string;
  status: "held" | "confirmed" | "expired" | "released" | "overridden";
}

export interface PaymentEventPayload {
  status: "pending" | "link_sent" | "paid" | "failed" | "refunded";
}

export interface TurnMetricsPayload {
  turn_id: string;
  endpoint_ms: number;
  stt_final_ms: number;
  llm_ttft_ms: number;
  tool_ms: number;
  tts_ttfb_ms: number;
  network_ms: number;
  ms_to_first_audio: number;
  mode: "optimized" | "naive";
  path: "llm" | "fast_path" | "safety";
}

export type DashboardEvent =
  | EventEnvelope<"transcript", TranscriptPayload>
  | EventEnvelope<"state_change", StateChangePayload>
  | EventEnvelope<"tool_call", ToolCallPayload>
  | EventEnvelope<"escalation", EscalationPayload>
  | EventEnvelope<"audit", AuditPayload>
  | EventEnvelope<"hold_update", HoldUpdatePayload>
  | EventEnvelope<"payment_event", PaymentEventPayload>
  | EventEnvelope<"turn_metrics", TurnMetricsPayload>;

/**
 * Normalize either nested `{type, session_id, ts, seq, payload}` or flat `{event/type, session_id, ts, seq, ...rest}`.
 */
export function normalizeIncomingEvent(raw: unknown): DashboardEvent | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  const type = (obj.type ?? obj.event) as string | undefined;
  const session_id = obj.session_id as string | undefined;
  if (!type || !session_id) return null;

  const ts = typeof obj.ts === "string" ? obj.ts : new Date().toISOString();
  const seq = typeof obj.seq === "number" ? obj.seq : Date.now();
  if (obj.payload && typeof obj.payload === "object") {
    return {
      type,
      session_id,
      ts,
      seq,
      payload: obj.payload as Record<string, unknown>,
    } as unknown as DashboardEvent;
  }

  const { type: _t, event: _e, session_id: _s, ts: _ts, seq: _q, ...rest } = obj;
  return {
    type,
    session_id,
    ts,
    seq,
    payload: rest,
  } as unknown as DashboardEvent;
}

/**
 * Build realistic multi-session mock events covering Journeys 1, 2, and 3 for standalone dashboard runs.
 */
export function buildMockDemoEvents(): DashboardEvent[] {
  const now = Date.now();
  const iso = (offsetMs: number) => new Date(now + offsetMs).toISOString();

  return [
    // Journey 1: New patient bed booking + hold + pending payment
    {
      type: "state_change",
      session_id: "call_j1_bed",
      ts: iso(-12000),
      seq: 1,
      payload: {
        from: "idle",
        to: "registering",
        reason: "new_patient_bed_request",
        collected_fields: {
          patient_name: "Aarav Kulkarni",
          phone: "******4321",
          dob: "**/**/1992",
          resource_type: "bed",
          ward: "Semi-Private",
        },
      },
    },
    {
      type: "transcript",
      session_id: "call_j1_bed",
      ts: iso(-11000),
      seq: 2,
      payload: {
        role: "caller",
        text: "Hi, I need to register as a new patient and book a semi-private bed for today.",
        partial: false,
      },
    },
    {
      type: "turn_metrics",
      session_id: "call_j1_bed",
      ts: iso(-10100),
      seq: 3,
      payload: {
        turn_id: "t1",
        endpoint_ms: 175,
        stt_final_ms: 210,
        llm_ttft_ms: 360,
        tool_ms: 120,
        tts_ttfb_ms: 195,
        network_ms: 55,
        ms_to_first_audio: 1115,
        mode: "optimized",
        path: "llm",
      },
    },
    {
      type: "tool_call",
      session_id: "call_j1_bed",
      ts: iso(-9200),
      seq: 4,
      payload: {
        name: "create_hold",
        args_masked: { resource_type: "bed", ward: "Semi-Private", phone: "******4321" },
        result_masked: { hold_id: "hold_bed_402", status: "held", deposit_inr: 5000 },
        ms: 142,
        ok: true,
      },
    },
    {
      type: "hold_update",
      session_id: "call_j1_bed",
      ts: iso(-9100),
      seq: 5,
      payload: {
        hold_id: "hold_bed_402",
        resource_type: "bed",
        expires_at: iso(480000),
        status: "held",
      },
    },
    {
      type: "payment_event",
      session_id: "call_j1_bed",
      ts: iso(-8800),
      seq: 6,
      payload: { status: "link_sent" },
    },
    {
      type: "transcript",
      session_id: "call_j1_bed",
      ts: iso(-8500),
      seq: 7,
      payload: {
        role: "agent",
        text: "I've placed an 8-minute hold on Semi-Private bed hold_bed_402 and sent your UPI payment link. Stay on the line while payment completes.",
        partial: false,
      },
    },
    {
      type: "audit",
      session_id: "call_j1_bed",
      ts: iso(-8400),
      seq: 8,
      payload: {
        actor: "booking_service",
        action: "bed_hold_created",
        detail_masked: "Hold hold_bed_402 created for caller ******4321 (Semi-Private)",
      },
    },

    // Journey 2: Returning patient Hinglish reschedule + confirmed bed example
    {
      type: "state_change",
      session_id: "call_j2_hinglish",
      ts: iso(-7000),
      seq: 1,
      payload: {
        from: "greeting",
        to: "rescheduling",
        reason: "returning_patient_lookup",
        collected_fields: {
          patient_name: "Neha Gupta",
          phone: "******8812",
          uhid: "****9041",
          department: "Cardiology",
          resource_type: "appointment",
        },
      },
    },
    {
      type: "transcript",
      session_id: "call_j2_hinglish",
      ts: iso(-6400),
      seq: 2,
      payload: {
        role: "caller",
        text: "Namaste, meri Dr. Sharma ki appointment kal subah 11 baje shift karni hai.",
        partial: false,
      },
    },
    {
      type: "tool_call",
      session_id: "call_j2_hinglish",
      ts: iso(-5600),
      seq: 3,
      payload: {
        name: "reschedule_appointment",
        args_masked: { uhid: "****9041", new_slot: "2026-12-13T11:00" },
        result_masked: { hold_id: "appt_778", status: "confirmed" },
        ms: 118,
        ok: true,
      },
    },
    {
      type: "hold_update",
      session_id: "call_j2_hinglish",
      ts: iso(-5500),
      seq: 4,
      payload: {
        hold_id: "appt_778",
        resource_type: "appointment",
        expires_at: iso(900000),
        status: "confirmed",
      },
    },
    {
      type: "turn_metrics",
      session_id: "call_j2_hinglish",
      ts: iso(-5400),
      seq: 5,
      payload: {
        turn_id: "t2",
        endpoint_ms: 165,
        stt_final_ms: 195,
        llm_ttft_ms: 0,
        tool_ms: 118,
        tts_ttfb_ms: 185,
        network_ms: 52,
        ms_to_first_audio: 715,
        mode: "optimized",
        path: "fast_path",
      },
    },
    {
      type: "transcript",
      session_id: "call_j2_hinglish",
      ts: iso(-5300),
      seq: 6,
      payload: {
        role: "agent",
        text: "Ji bilkul, aapki Dr. Sharma ke saath appointment kal subah 11:00 baje confirm ho gayi hai.",
        partial: false,
      },
    },

    // Journey 3: Urgent symptom -> deterministic safety bypass + escalation handoff
    {
      type: "state_change",
      session_id: "call_j3_safety",
      ts: iso(-4000),
      seq: 1,
      payload: {
        from: "greeting",
        to: "escalated",
        reason: "deterministic_safety_red_flag",
        collected_fields: {
          patient_name: "Rohan Verma",
          phone: "******1190",
          detected_category: "chest_pain",
        },
      },
    },
    {
      type: "transcript",
      session_id: "call_j3_safety",
      ts: iso(-3600),
      seq: 2,
      payload: {
        role: "caller",
        text: "Mere father ko abhi seene mein dard aur saans lene mein dikkat ho rahi hai.",
        partial: false,
      },
    },
    {
      type: "turn_metrics",
      session_id: "call_j3_safety",
      ts: iso(-3200),
      seq: 3,
      payload: {
        turn_id: "t1",
        endpoint_ms: 140,
        stt_final_ms: 160,
        llm_ttft_ms: 0,
        tool_ms: 4,
        tts_ttfb_ms: 120,
        network_ms: 45,
        ms_to_first_audio: 469,
        mode: "optimized",
        path: "safety",
      },
    },
    {
      type: "transcript",
      session_id: "call_j3_safety",
      ts: iso(-3100),
      seq: 4,
      payload: {
        role: "agent",
        text: "Main aapko abhi hamare staff se connect kar rahi hoon; agar yeh emergency hai toh please turant 108 par call karein.",
        partial: false,
      },
    },
    {
      type: "escalation",
      session_id: "call_j3_safety",
      ts: iso(-3050),
      seq: 5,
      payload: {
        handoff_id: "hoff_9a21f",
        reason: "chest_pain",
        urgency: "emergency",
        summary: "Caller (******1190) reported father experiencing chest pain and breathing difficulty (Hinglish). LLM bypassed.",
        collected_fields: {
          patient_name: "Rohan Verma",
          phone: "******1190",
          category: "chest_pain",
        },
        last_5_turns: [
          { role: "agent", text: "Namaste! Cassette Hospital Reception. How may I help you?" },
          {
            role: "caller",
            text: "Mere father ko abhi seene mein dard aur saans lene mein dikkat ho rahi hai.",
          },
          {
            role: "agent",
            text: "Main aapko abhi hamare staff se connect kar rahi hoon; agar yeh emergency hai toh please turant 108 par call karein.",
          },
        ],
      },
    },
    {
      type: "audit",
      session_id: "call_j3_safety",
      ts: iso(-3000),
      seq: 6,
      payload: {
        actor: "safety_rules_engine",
        action: "llm_bypass_escalation",
        detail_masked: "Matched chest_pain in 1.2ms; pushed HandoffPacket hoff_9a21f for ******1190",
      },
    },
  ];
}
