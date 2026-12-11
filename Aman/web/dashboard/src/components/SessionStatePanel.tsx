import React from "react";
import type { SessionState } from "../hooks/useDashboardStore";

interface SessionStatePanelProps {
  session: SessionState;
}

export const SessionStatePanel: React.FC<SessionStatePanelProps> = ({ session }) => {
  const entries = Object.entries(session.collectedFields);

  return (
    <section
      aria-label="Session State and Extracted Fields"
      className="rounded-xl border border-slate-700 bg-slate-900 p-4 shadow-sm"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-200">
          State &amp; Masked Fields
        </h2>
        <span className="rounded-full bg-cyan-950 px-3 py-0.5 font-mono text-xs font-semibold text-cyan-300 ring-1 ring-cyan-700">
          {session.currentState}
        </span>
      </div>

      {session.stateReason && (
        <p className="mb-3 text-xs text-slate-400">
          Last transition: <span className="font-mono text-slate-200">{session.stateReason}</span>
        </p>
      )}

      {entries.length === 0 ? (
        <p className="text-sm text-slate-400">No fields extracted yet.</p>
      ) : (
        <dl className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          {entries.map(([key, val]) => (
            <div key={key} className="rounded-lg border border-slate-800 bg-slate-950 px-3 py-2">
              <dt className="text-xs uppercase tracking-wider text-slate-400">{key}</dt>
              <dd className="mt-0.5 font-mono text-sm font-semibold text-slate-100">
                {String(val)}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
};
