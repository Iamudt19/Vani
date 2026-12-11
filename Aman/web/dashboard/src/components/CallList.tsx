import React from "react";
import type { SessionState } from "../hooks/useDashboardStore";

interface CallListProps {
  sessions: SessionState[];
  selectedSessionId: string;
  onSelect: (sessionId: string) => void;
}

export const CallList: React.FC<CallListProps> = ({
  sessions,
  selectedSessionId,
  onSelect,
}) => {
  const handleKeyDown = (e: React.KeyboardEvent, idx: number) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      const next = sessions[(idx + 1) % sessions.length];
      if (next) onSelect(next.session_id);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      const prev = sessions[(idx - 1 + sessions.length) % sessions.length];
      if (prev) onSelect(prev.session_id);
    }
  };

  return (
    <aside
      aria-label="Live Calls"
      className="rounded-xl border border-slate-700 bg-slate-900 p-4 shadow-sm"
    >
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-200">
          Live Calls ({sessions.length})
        </h2>
        <span className="text-xs text-slate-400">↑/↓ keys</span>
      </div>

      {sessions.length === 0 ? (
        <p className="text-sm text-slate-400">No active calls yet.</p>
      ) : (
        <ul role="listbox" aria-label="Call sessions" className="space-y-2">
          {sessions.map((s, idx) => {
            const isSelected = s.session_id === selectedSessionId;
            const hasOpenEscalation = s.escalations.some((esc) => !esc.acknowledged);
            const hasEmergency = s.escalations.some((esc) => esc.urgency === "emergency");
            const patientName =
              typeof s.collectedFields.patient_name === "string"
                ? s.collectedFields.patient_name
                : s.session_id;

            return (
              <li key={s.session_id}>
                <button
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  onClick={() => onSelect(s.session_id)}
                  onKeyDown={(e) => handleKeyDown(e, idx)}
                  className={`w-full rounded-lg border p-3 text-left transition ${
                    isSelected
                      ? "border-cyan-400 bg-slate-800 text-white"
                      : "border-slate-800 bg-slate-950/70 text-slate-200 hover:border-slate-600 hover:bg-slate-800/60"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-semibold">{patientName}</span>
                    {hasOpenEscalation && (
                      <span
                        className={`rounded-full px-2 py-0.5 text-xs font-bold uppercase ${
                          hasEmergency
                            ? "bg-rose-700 text-white"
                            : "bg-amber-700 text-white"
                        }`}
                      >
                        {hasEmergency ? "Emergency" : "Escalated"}
                      </span>
                    )}
                  </div>
                  <div className="mt-1 flex items-center justify-between text-xs text-slate-400">
                    <span className="font-mono">{s.session_id}</span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-cyan-300">
                      {s.currentState}
                    </span>
                  </div>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
};
