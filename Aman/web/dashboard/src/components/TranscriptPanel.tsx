import React from "react";
import type { TranscriptEntry } from "../hooks/useDashboardStore";

interface TranscriptPanelProps {
  transcripts: TranscriptEntry[];
  sessionId: string;
}

export const TranscriptPanel: React.FC<TranscriptPanelProps> = ({
  transcripts,
  sessionId,
}) => {
  return (
    <section
      aria-label="Live Transcript"
      aria-live="polite"
      className="rounded-xl border border-slate-700 bg-slate-900 p-4 shadow-sm"
    >
      <div className="mb-3 flex items-center justify-between border-b border-slate-800 pb-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-200">
          Live Transcript
        </h2>
        <span className="font-mono text-xs text-slate-400">{sessionId}</span>
      </div>

      {transcripts.length === 0 ? (
        <p className="text-sm text-slate-400">Waiting for caller audio…</p>
      ) : (
        <ol className="max-h-80 space-y-2.5 overflow-y-auto pr-1">
          {transcripts.map((item) => {
            const isCaller = item.role === "caller";
            const isSystem = item.role === "system";
            return (
              <li
                key={`${item.seq}-${item.role}`}
                className={`rounded-lg border p-3 ${
                  isCaller
                    ? "border-slate-700 bg-slate-950 text-slate-100"
                    : isSystem
                      ? "border-amber-700/60 bg-amber-950/30 text-amber-100"
                      : "border-cyan-800/60 bg-cyan-950/30 text-cyan-50"
                }`}
              >
                <div className="mb-1 flex items-center justify-between text-xs">
                  <span className="font-bold uppercase tracking-wider text-slate-300">
                    {item.role}
                    {item.partial ? " (partial…)" : ""}
                  </span>
                  <time className="font-mono text-slate-400">
                    {new Date(item.ts).toLocaleTimeString()}
                  </time>
                </div>
                <p className="leading-relaxed">{item.text}</p>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
};
