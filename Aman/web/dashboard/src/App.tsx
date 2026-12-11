import React, { useEffect, useState } from "react";
import { CallList } from "./components/CallList";
import { EscalationPanel } from "./components/EscalationPanel";
import { HoldsAndPaymentPanel } from "./components/HoldsAndPaymentPanel";
import { SessionStatePanel } from "./components/SessionStatePanel";
import { ToolAuditPanel } from "./components/ToolAuditPanel";
import { TranscriptPanel } from "./components/TranscriptPanel";
import { useDashboardStore } from "./hooks/useDashboardStore";
// Swap LatencyPanelStub with Udit's LatencyPanel once merged.
import { LatencyPanelStub as LatencyPanel } from "./stubs/LatencyPanelStub";

export const App: React.FC = () => {
  const {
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
  } = useDashboardStore();

  const [largeText, setLargeText] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("cassette_large_text") === "true";
    } catch {
      return false;
    }
  });

  useEffect(() => {
    document.documentElement.classList.toggle("large-text", largeText);
    try {
      window.localStorage.setItem("cassette_large_text", String(largeText));
    } catch {
      // ignore storage errors
    }
  }, [largeText]);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <a
        href="#main-dashboard"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:bg-cyan-500 focus:px-4 focus:py-2 focus:font-semibold focus:text-slate-950"
      >
        Skip to dashboard content
      </a>

      <header className="border-b border-slate-800 bg-slate-900/90 px-4 py-3 sm:px-6">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold tracking-tight text-white sm:text-xl">
              Cassette Hospital — Voice AI Reception &amp; Triage Dashboard
            </h1>
            <p className="text-xs text-slate-400">
              PS-01 · Live WebSocket stream · Endpoint:{" "}
              <code className="text-slate-300">{mockMode ? "mock://demo-journeys" : wsUrl}</code>
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span
              aria-live="polite"
              className={`rounded-full px-3 py-1 text-xs font-semibold uppercase ${
                wsStatus === "connected"
                  ? "bg-emerald-950 text-emerald-300 ring-1 ring-emerald-700"
                  : wsStatus === "mock"
                    ? "bg-cyan-950 text-cyan-300 ring-1 ring-cyan-700"
                    : "bg-rose-950 text-rose-300 ring-1 ring-rose-700"
              }`}
            >
              {wsStatus === "mock" ? "Mock Stream" : `WS: ${wsStatus}`}
            </span>

            <button
              type="button"
              onClick={() => setMockMode((v) => !v)}
              className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-semibold text-slate-100 hover:bg-slate-700"
            >
              {mockMode ? "Switch to Live WS" : "Switch to Mock Stream"}
            </button>

            <button
              type="button"
              onClick={replayLiveDemoTurn}
              className="rounded-lg border border-cyan-700 bg-cyan-950 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-900"
            >
              Simulate Live Turn
            </button>

            <button
              type="button"
              aria-pressed={largeText}
              onClick={() => setLargeText((v) => !v)}
              className={`rounded-lg border px-3 py-1.5 text-xs font-semibold ${
                largeText
                  ? "border-amber-400 bg-amber-950 text-amber-200"
                  : "border-slate-700 bg-slate-800 text-slate-200 hover:bg-slate-700"
              }`}
            >
              {largeText ? "Large Text: ON" : "Large Text: OFF"}
            </button>
          </div>
        </div>
      </header>

      <main
        id="main-dashboard"
        className="mx-auto grid max-w-7xl grid-cols-1 gap-4 p-4 sm:p-6 lg:grid-cols-12"
      >
        <div className="lg:col-span-3">
          <CallList
            sessions={sessionList}
            selectedSessionId={selectedSessionId}
            onSelect={setSelectedSessionId}
          />
        </div>

        <div className="space-y-4 lg:col-span-9">
          {!activeSession ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900 p-8 text-center text-slate-400">
              Select a call or wait for incoming WebSocket events.
            </div>
          ) : (
            <>
              <EscalationPanel
                escalations={activeSession.escalations}
                sessionId={activeSession.session_id}
                onAcknowledge={acknowledgeEscalation}
              />

              <LatencyPanel metrics={activeSession.turnMetrics} />

              <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                <TranscriptPanel
                  transcripts={activeSession.transcripts}
                  sessionId={activeSession.session_id}
                />
                <div className="space-y-4">
                  <SessionStatePanel session={activeSession} />
                  <HoldsAndPaymentPanel
                    session={activeSession}
                    nowMs={nowMs}
                    onSimulatePaymentSuccess={simulatePaymentSuccess}
                    onOverrideBed={overrideBedHold}
                  />
                </div>
              </div>

              <ToolAuditPanel
                toolCalls={activeSession.toolCalls}
                auditLog={auditLog}
              />
            </>
          )}
        </div>
      </main>
    </div>
  );
};

export default App;
