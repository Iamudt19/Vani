import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  buildMockDemoEvents,
  normalizeIncomingEvent,
  type AuditPayload,
  type DashboardEvent,
  type EscalationPayload,
  type HoldUpdatePayload,
  type PaymentEventPayload,
  type ToolCallPayload,
  type TranscriptPayload,
  type TurnMetricsPayload,
} from "../stubs/eventsStub";

export interface TranscriptEntry extends TranscriptPayload {
  seq: number;
  ts: string;
}

export interface AuditEntry extends AuditPayload {
  seq: number;
  ts: string;
  session_id: string;
}

export interface ToolCallEntry extends ToolCallPayload {
  seq: number;
  ts: string;
}

export interface EscalationEntry extends EscalationPayload {
  seq: number;
  ts: string;
  acknowledged: boolean;
}

export interface SessionState {
  session_id: string;
  currentState: string;
  stateReason: string;
  lastUpdatedTs: string;
  collectedFields: Record<string, unknown>;
  transcripts: TranscriptEntry[];
  toolCalls: ToolCallEntry[];
  escalations: EscalationEntry[];
  holds: Record<string, HoldUpdatePayload>;
  paymentStatus: PaymentEventPayload["status"] | null;
  turnMetrics: TurnMetricsPayload[];
  seenSeqs: Record<number, true>;
}

export type WsStatus = "connected" | "connecting" | "disconnected" | "mock";

function createEmptySession(sessionId: string, ts: string): SessionState {
  return {
    session_id: sessionId,
    currentState: "idle",
    stateReason: "",
    lastUpdatedTs: ts,
    collectedFields: {},
    transcripts: [],
    toolCalls: [],
    escalations: [],
    holds: {},
    paymentStatus: null,
    turnMetrics: [],
    seenSeqs: {},
  };
}

function applyEvent(
  prevSessions: Record<string, SessionState>,
  prevAudits: AuditEntry[],
  event: DashboardEvent,
): { sessions: Record<string, SessionState>; audits: AuditEntry[] } {
  const existing = prevSessions[event.session_id] ?? createEmptySession(event.session_id, event.ts);
  if (existing.seenSeqs[event.seq] && event.type !== "transcript") {
    return { sessions: prevSessions, audits: prevAudits };
  }

  const nextSession: SessionState = {
    ...existing,
    lastUpdatedTs: event.ts,
    seenSeqs: { ...existing.seenSeqs, [event.seq]: true },
  };
  let nextAudits = prevAudits;

  switch (event.type) {
    case "transcript": {
      const payload = event.payload;
      const list = [...existing.transcripts];
      const last = list[list.length - 1];
      if (last && last.partial && last.role === payload.role) {
        list[list.length - 1] = { ...payload, seq: event.seq, ts: event.ts };
      } else {
        list.push({ ...payload, seq: event.seq, ts: event.ts });
      }
      nextSession.transcripts = list;
      break;
    }
    case "state_change": {
      nextSession.currentState = event.payload.to;
      nextSession.stateReason = event.payload.reason;
      if (event.payload.collected_fields) {
        nextSession.collectedFields = {
          ...existing.collectedFields,
          ...event.payload.collected_fields,
        };
      }
      break;
    }
    case "tool_call": {
      nextSession.toolCalls = [
        ...existing.toolCalls,
        { ...event.payload, seq: event.seq, ts: event.ts },
      ];
      break;
    }
    case "escalation": {
      nextSession.escalations = [
        ...existing.escalations,
        { ...event.payload, seq: event.seq, ts: event.ts, acknowledged: false },
      ];
      nextSession.collectedFields = {
        ...existing.collectedFields,
        ...event.payload.collected_fields,
      };
      break;
    }
    case "audit": {
      nextAudits = [
        ...prevAudits,
        { ...event.payload, seq: event.seq, ts: event.ts, session_id: event.session_id },
      ];
      break;
    }
    case "hold_update": {
      nextSession.holds = {
        ...existing.holds,
        [event.payload.hold_id]: event.payload,
      };
      break;
    }
    case "payment_event": {
      nextSession.paymentStatus = event.payload.status;
      break;
    }
    case "turn_metrics": {
      nextSession.turnMetrics = [...existing.turnMetrics, event.payload];
      break;
    }
  }

  return {
    sessions: { ...prevSessions, [event.session_id]: nextSession },
    audits: nextAudits,
  };
}

export function useDashboardStore() {
  const wsUrl = (import.meta.env.VITE_WS_URL as string | undefined) || "ws://localhost:8000/ws/dashboard";
  const mockDefault = ((import.meta.env.VITE_ENABLE_MOCK_STREAM as string | undefined) ?? "true") === "true";
  const webhookUrl = (import.meta.env.VITE_SIMULATE_PAYMENT_WEBHOOK_URL as string | undefined) || "";

  const [mockMode, setMockMode] = useState<boolean>(mockDefault);
  const [wsStatus, setWsStatus] = useState<WsStatus>(mockDefault ? "mock" : "connecting");
  const [sessions, setSessions] = useState<Record<string, SessionState>>({});
  const [auditLog, setAuditLog] = useState<AuditEntry[]>([]);
  const [selectedSessionId, setSelectedSessionId] = useState<string>("");
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  const wsRef = useRef<WebSocket | null>(null);
  const localSeqRef = useRef<number>(1000);

  const ingestEvent = useCallback((event: DashboardEvent) => {
    setSessions((prevSessions) => {
      let updatedAudits: AuditEntry[] | null = null;
      setAuditLog((prevAudits) => {
        const res = applyEvent(prevSessions, prevAudits, event);
        updatedAudits = res.audits;
        return res.audits;
      });
      // Compute next sessions cleanly in pure state updater.
      const res = applyEvent(prevSessions, updatedAudits ?? [], event);
      return res.sessions;
    });
  }, []);

  // Actually apply both atomically via combined state so React StrictMode never double-appends audit entries.
  const [state, setState] = useState<{
    sessions: Record<string, SessionState>;
    audits: AuditEntry[];
  }>({ sessions: {}, audits: [] });

  const dispatchEvent = useCallback((event: DashboardEvent) => {
    setState((prev) => applyEvent(prev.sessions, prev.audits, event));
  }, []);

  // Synchronize convenience references
  useEffect(() => {
    setSessions(state.sessions);
    setAuditLog(state.audits);
    setSelectedSessionId((curr) => {
      if (curr && state.sessions[curr]) return curr;
      const ids = Object.keys(state.sessions);
      return ids[0] ?? "";
    });
  }, [state]);

  // Live 1-second ticker for hold countdown timers
  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  // Load mock stream or connect WebSocket
  useEffect(() => {
    if (mockMode) {
      setWsStatus("mock");
      const seed = buildMockDemoEvents();
      let acc = { sessions: {} as Record<string, SessionState>, audits: [] as AuditEntry[] };
      for (const evt of seed) {
        acc = applyEvent(acc.sessions, acc.audits, evt);
      }
      setState(acc);
      setSelectedSessionId("call_j1_bed");
      return;
    }

    let cancelled = false;
    let reconnectTimer: number | undefined;

    const connect = () => {
      if (cancelled) return;
      setWsStatus("connecting");
      const ws = new WebSocket(wsUrl);
      wsRef.current = ws;

      ws.onopen = () => {
        if (!cancelled) setWsStatus("connected");
      };

      ws.onmessage = (msg) => {
        try {
          const parsed = JSON.parse(String(msg.data));
          const normalized = normalizeIncomingEvent(parsed);
          if (normalized) dispatchEvent(normalized);
        } catch {
          // Ignore malformed WS payloads cleanly
        }
      };

      ws.onerror = () => {
        ws.close();
      };

      ws.onclose = () => {
        if (cancelled) return;
        setWsStatus("disconnected");
        reconnectTimer = window.setTimeout(connect, 2000);
      };
    };

    connect();
    return () => {
      cancelled = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      wsRef.current?.close();
      wsRef.current = null;
    };
  }, [mockMode, wsUrl, dispatchEvent]);

  const nextLocalSeq = () => {
    localSeqRef.current += 1;
    return localSeqRef.current;
  };

  const replayLiveDemoTurn = useCallback(() => {
    const targetSession = selectedSessionId || "call_j1_bed";
    const ts = new Date().toISOString();
    dispatchEvent({
      type: "transcript",
      session_id: targetSession,
      ts,
      seq: nextLocalSeq(),
      payload: {
        role: "caller",
        text: "Can you confirm the visiting hours while I complete the UPI payment?",
        partial: false,
      },
    });
    window.setTimeout(() => {
      dispatchEvent({
        type: "tool_call",
        session_id: targetSession,
        ts: new Date().toISOString(),
        seq: nextLocalSeq(),
        payload: {
          name: "knowledge_search",
          args_masked: { query: "visiting hours", lang: "en" },
          result_masked: { source_id: "kb_visiting_hours_en", confidence: 0.93 },
          ms: 8,
          ok: true,
        },
      });
      dispatchEvent({
        type: "turn_metrics",
        session_id: targetSession,
        ts: new Date().toISOString(),
        seq: nextLocalSeq(),
        payload: {
          turn_id: `t_${nextLocalSeq()}`,
          endpoint_ms: 150,
          stt_final_ms: 185,
          llm_ttft_ms: 0,
          tool_ms: 8,
          tts_ttfb_ms: 170,
          network_ms: 48,
          ms_to_first_audio: 561,
          mode: "optimized",
          path: "fast_path",
        },
      });
      dispatchEvent({
        type: "transcript",
        session_id: targetSession,
        ts: new Date().toISOString(),
        seq: nextLocalSeq(),
        payload: {
          role: "agent",
          text: "Visiting hours are 11 AM to 1 PM and 5 PM to 7 PM daily (Source: kb_visiting_hours_en).",
          partial: false,
        },
      });
    }, 350);
  }, [selectedSessionId, dispatchEvent]);

  const simulatePaymentSuccess = useCallback(
    async (sessionId: string) => {
      const ts = new Date().toISOString();
      const session = state.sessions[sessionId];
      if (!session) return;

      if (webhookUrl) {
        try {
          await fetch(webhookUrl, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ session_id: sessionId, status: "paid", source: "dashboard_sim" }),
          });
        } catch {
          // Proceed with local dashboard simulation even if webhook target is offline
        }
      }

      if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(
          JSON.stringify({ action: "simulate_payment_success", session_id: sessionId }),
        );
      }

      dispatchEvent({
        type: "payment_event",
        session_id: sessionId,
        ts,
        seq: nextLocalSeq(),
        payload: { status: "paid" },
      });

      for (const hold of Object.values(session.holds)) {
        if (hold.status === "held") {
          dispatchEvent({
            type: "hold_update",
            session_id: sessionId,
            ts,
            seq: nextLocalSeq(),
            payload: { ...hold, status: "confirmed" },
          });
        }
      }

      dispatchEvent({
        type: "state_change",
        session_id: sessionId,
        ts,
        seq: nextLocalSeq(),
        payload: { from: session.currentState, to: "confirmed", reason: "payment_webhook_paid" },
      });

      dispatchEvent({
        type: "transcript",
        session_id: sessionId,
        ts,
        seq: nextLocalSeq(),
        payload: {
          role: "agent",
          text: "Payment received! Your booking is now confirmed and your receipt has been sent.",
          partial: false,
        },
      });

      dispatchEvent({
        type: "audit",
        session_id: sessionId,
        ts,
        seq: nextLocalSeq(),
        payload: {
          actor: "dashboard_operator",
          action: "simulate_payment_success",
          detail_masked: `Simulated payment_event=paid for ${sessionId}; proactive voice confirmation triggered.`,
        },
      });
    },
    [state.sessions, webhookUrl, dispatchEvent],
  );

  const overrideBedHold = useCallback(
    (sessionId: string, holdId: string) => {
      const session = state.sessions[sessionId];
      const hold = session?.holds[holdId];
      if (!hold) return;
      const ts = new Date().toISOString();

      if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(
          JSON.stringify({ action: "staff_bed_override", session_id: sessionId, hold_id: holdId }),
        );
      }

      dispatchEvent({
        type: "hold_update",
        session_id: sessionId,
        ts,
        seq: nextLocalSeq(),
        payload: { ...hold, status: "overridden" },
      });

      dispatchEvent({
        type: "audit",
        session_id: sessionId,
        ts,
        seq: nextLocalSeq(),
        payload: {
          actor: "bed_coordinator_staff",
          action: "confirmed_bed_override",
          detail_masked: `Staff overrode bed allocation ${holdId} on session ${sessionId}.`,
        },
      });
    },
    [state.sessions, dispatchEvent],
  );

  const acknowledgeEscalation = useCallback((sessionId: string, seq: number) => {
    setState((prev) => {
      const session = prev.sessions[sessionId];
      if (!session) return prev;
      const updatedEscalations = session.escalations.map((e) =>
        e.seq === seq ? { ...e, acknowledged: true } : e,
      );
      const nextSessions = {
        ...prev.sessions,
        [sessionId]: { ...session, escalations: updatedEscalations },
      };
      const nextAudits: AuditEntry[] = [
        ...prev.audits,
        {
          actor: "triage_staff",
          action: "escalation_acknowledged",
          detail_masked: `Acknowledged escalation seq=${seq} for ${sessionId}`,
          seq: nextLocalSeq(),
          ts: new Date().toISOString(),
          session_id: sessionId,
        },
      ];
      return { sessions: nextSessions, audits: nextAudits };
    });
  }, []);

  const sessionList = useMemo(
    () =>
      Object.values(sessions).sort((a, b) =>
        b.lastUpdatedTs.localeCompare(a.lastUpdatedTs),
      ),
    [sessions],
  );

  const activeSession = selectedSessionId ? sessions[selectedSessionId] ?? null : null;

  // Avoid unused warning if needed
  void ingestEvent;

  return {
    wsStatus,
    wsUrl,
    mockMode,
    setMockMode,
    sessionList,
    activeSession,
    selectedSessionId,
    setSelectedSessionId,
    auditLog,
    nowMs,
    replayLiveDemoTurn,
    simulatePaymentSuccess,
    overrideBedHold,
    acknowledgeEscalation,
  };
}
