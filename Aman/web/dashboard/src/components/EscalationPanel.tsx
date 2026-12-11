import React from "react";
import type { EscalationEntry } from "../hooks/useDashboardStore";

interface EscalationPanelProps {
  escalations: EscalationEntry[];
  sessionId: string;
  onAcknowledge: (sessionId: string, seq: number) => void;
}

export const EscalationPanel: React.FC<EscalationPanelProps> = ({
  escalations,
  sessionId,
  onAcknowledge,
}) => {
  return (
    <section
      aria-label="Escalation Alerts and Handoff Packets"
      aria-live="assertive"
      className="rounded-xl border border-rose-800/70 bg-slate-900 p-4 shadow-sm"
    >
      <div className="mb-3 flex items-center justify-between border-b border-slate-800 pb-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-rose-300">
          Escalation Alerts &amp; Handoff Packets
        </h2>
        <span className="font-mono text-xs text-slate-400">
          {escalations.filter((e) => !e.acknowledged).length} open
        </span>
      </div>

      {escalations.length === 0 ? (
        <p className="text-sm text-slate-400">
          No active escalations for this call. Deterministic safety monitors every turn.
        </p>
      ) : (
        <div className="space-y-3">
          {escalations.map((esc) => (
            <article
              key={`${esc.seq}-${esc.reason}`}
              className={`rounded-lg border p-3.5 ${
                esc.urgency === "emergency"
                  ? "border-rose-500 bg-rose-950/50"
                  : "border-amber-500 bg-amber-950/40"
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`rounded px-2 py-0.5 text-xs font-bold uppercase ${
                      esc.urgency === "emergency"
                        ? "bg-rose-600 text-white"
                        : "bg-amber-600 text-white"
                    }`}
                  >
                    {esc.urgency}
                  </span>
                  <span className="font-semibold text-white">{esc.reason}</span>
                  {esc.handoff_id && (
                    <span className="font-mono text-xs text-slate-300">{esc.handoff_id}</span>
                  )}
                </div>

                <button
                  type="button"
                  disabled={esc.acknowledged}
                  onClick={() => onAcknowledge(sessionId, esc.seq)}
                  className={`rounded px-2.5 py-1 text-xs font-semibold ${
                    esc.acknowledged
                      ? "cursor-default bg-slate-800 text-slate-400"
                      : "bg-white text-slate-950 hover:bg-slate-200"
                  }`}
                >
                  {esc.acknowledged ? "Acknowledged" : "Acknowledge Handoff"}
                </button>
              </div>

              <p className="mt-2 text-sm text-slate-100">{esc.summary}</p>

              <div className="mt-3 grid gap-3 md:grid-cols-2">
                <div className="rounded bg-slate-950/80 p-2.5">
                  <h3 className="text-xs font-semibold uppercase text-slate-400">
                    Collected Fields (Masked)
                  </h3>
                  <pre className="mt-1 overflow-x-auto font-mono text-xs text-slate-200">
                    {JSON.stringify(esc.collected_fields, null, 2)}
                  </pre>
                </div>

                <div className="rounded bg-slate-950/80 p-2.5">
                  <h3 className="text-xs font-semibold uppercase text-slate-400">
                    Last 5 Turns
                  </h3>
                  <ul className="mt-1 space-y-1 text-xs text-slate-200">
                    {esc.last_5_turns.length === 0 ? (
                      <li className="text-slate-400">No prior turns recorded.</li>
                    ) : (
                      esc.last_5_turns.map((turn, i) => (
                        <li key={i}>
                          <strong className="uppercase text-cyan-300">{turn.role}:</strong>{" "}
                          {turn.text}
                        </li>
                      ))
                    )}
                  </ul>
                </div>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
};
