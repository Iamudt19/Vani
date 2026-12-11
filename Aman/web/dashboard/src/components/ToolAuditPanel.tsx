import React, { useState } from "react";
import type { AuditEntry, ToolCallEntry } from "../hooks/useDashboardStore";

interface ToolAuditPanelProps {
  toolCalls: ToolCallEntry[];
  auditLog: AuditEntry[];
}

export const ToolAuditPanel: React.FC<ToolAuditPanelProps> = ({
  toolCalls,
  auditLog,
}) => {
  const [tab, setTab] = useState<"tools" | "audit">("tools");

  return (
    <section
      aria-label="Tool Calls and Append-Only Audit Log"
      className="rounded-xl border border-slate-700 bg-slate-900 p-4 shadow-sm"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
        <div role="tablist" aria-label="Logs View" className="flex gap-2">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "tools"}
            onClick={() => setTab("tools")}
            className={`rounded-lg px-3 py-1 text-xs font-semibold uppercase tracking-wide ${
              tab === "tools"
                ? "bg-cyan-600 text-white"
                : "bg-slate-800 text-slate-300 hover:bg-slate-700"
            }`}
          >
            Tool Calls ({toolCalls.length})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "audit"}
            onClick={() => setTab("audit")}
            className={`rounded-lg px-3 py-1 text-xs font-semibold uppercase tracking-wide ${
              tab === "audit"
                ? "bg-cyan-600 text-white"
                : "bg-slate-800 text-slate-300 hover:bg-slate-700"
            }`}
          >
            Append-Only Audit ({auditLog.length})
          </button>
        </div>
        <span className="text-xs text-slate-400">All PII masked</span>
      </div>

      {tab === "tools" ? (
        toolCalls.length === 0 ? (
          <p className="text-sm text-slate-400">No tool calls yet in this session.</p>
        ) : (
          <div className="max-h-72 space-y-2 overflow-y-auto pr-1">
            {toolCalls.map((tc) => (
              <div
                key={`${tc.seq}-${tc.name}`}
                className="rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono font-bold text-cyan-300">{tc.name}</span>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-slate-300">{tc.ms} ms</span>
                    <span
                      className={`rounded px-1.5 py-0.5 font-semibold ${
                        tc.ok
                          ? "bg-emerald-950 text-emerald-300"
                          : "bg-rose-950 text-rose-300"
                      }`}
                    >
                      {tc.ok ? "OK" : "ERR"}
                    </span>
                  </div>
                </div>
                <div className="mt-2 grid gap-2 sm:grid-cols-2">
                  <div>
                    <span className="text-slate-400">args_masked:</span>
                    <pre className="mt-0.5 overflow-x-auto font-mono text-slate-200">
                      {JSON.stringify(tc.args_masked)}
                    </pre>
                  </div>
                  <div>
                    <span className="text-slate-400">result_masked:</span>
                    <pre className="mt-0.5 overflow-x-auto font-mono text-slate-200">
                      {JSON.stringify(tc.result_masked)}
                    </pre>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )
      ) : auditLog.length === 0 ? (
        <p className="text-sm text-slate-400">No audit records yet.</p>
      ) : (
        <ol className="max-h-72 space-y-1.5 overflow-y-auto pr-1 font-mono text-xs">
          {auditLog.map((entry, idx) => (
            <li
              key={`${entry.session_id}-${entry.seq}-${idx}`}
              className="rounded border border-slate-800 bg-slate-950 px-3 py-2 text-slate-200"
            >
              <span className="text-slate-400">[{new Date(entry.ts).toLocaleTimeString()}]</span>{" "}
              <span className="text-cyan-300">{entry.session_id}</span>{" "}
              <span className="text-amber-300">{entry.actor}</span>{" "}
              <span className="font-bold">{entry.action}</span> — {entry.detail_masked}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
};
