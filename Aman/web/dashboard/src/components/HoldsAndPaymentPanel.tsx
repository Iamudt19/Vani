import React from "react";
import type { SessionState } from "../hooks/useDashboardStore";

interface HoldsAndPaymentPanelProps {
  session: SessionState;
  nowMs: number;
  onSimulatePaymentSuccess: (sessionId: string) => void;
  onOverrideBed: (sessionId: string, holdId: string) => void;
}

function formatCountdown(expiresAtIso: string, nowMs: number): string {
  const target = Date.parse(expiresAtIso);
  if (Number.isNaN(target)) return "--:--";
  const diffSec = Math.max(0, Math.floor((target - nowMs) / 1000));
  const mins = String(Math.floor(diffSec / 60)).padStart(2, "0");
  const secs = String(diffSec % 60).padStart(2, "0");
  return `${mins}:${secs}`;
}

export const HoldsAndPaymentPanel: React.FC<HoldsAndPaymentPanelProps> = ({
  session,
  nowMs,
  onSimulatePaymentSuccess,
  onOverrideBed,
}) => {
  const holds = Object.values(session.holds);

  return (
    <section
      aria-label="Holds and Payment Controls"
      className="rounded-xl border border-slate-700 bg-slate-900 p-4 shadow-sm"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-200">
          Holds &amp; Same-Call Payment
        </h2>
        <div className="flex items-center gap-2">
          <span className="text-xs text-slate-400">Payment:</span>
          <span
            className={`rounded-full px-2.5 py-0.5 font-mono text-xs font-semibold ${
              session.paymentStatus === "paid"
                ? "bg-emerald-950 text-emerald-300 ring-1 ring-emerald-700"
                : session.paymentStatus === "failed"
                  ? "bg-rose-950 text-rose-300 ring-1 ring-rose-700"
                  : "bg-amber-950 text-amber-300 ring-1 ring-amber-700"
            }`}
          >
            {session.paymentStatus ?? "none"}
          </span>
        </div>
      </div>

      <div className="mb-4 flex flex-wrap gap-2">
        <button
          type="button"
          onClick={() => onSimulatePaymentSuccess(session.session_id)}
          className="rounded-lg bg-emerald-600 px-3.5 py-2 text-sm font-semibold text-white hover:bg-emerald-500 active:bg-emerald-700"
        >
          Simulate payment success
        </button>
      </div>

      {holds.length === 0 ? (
        <p className="text-sm text-slate-400">No appointment or bed holds for this call.</p>
      ) : (
        <ul className="space-y-2.5">
          {holds.map((hold) => {
            const countdown = formatCountdown(hold.expires_at, nowMs);
            const canOverrideBed =
              hold.resource_type === "bed" &&
              (hold.status === "confirmed" || hold.status === "held");

            return (
              <li
                key={hold.hold_id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-950 p-3"
              >
                <div>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-sm font-bold text-slate-100">
                      {hold.hold_id}
                    </span>
                    <span className="rounded bg-slate-800 px-2 py-0.5 text-xs uppercase text-cyan-300">
                      {hold.resource_type}
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 font-mono text-xs font-semibold ${
                        hold.status === "confirmed"
                          ? "bg-emerald-950 text-emerald-300"
                          : hold.status === "overridden"
                            ? "bg-purple-950 text-purple-300"
                            : "bg-amber-950 text-amber-300"
                      }`}
                    >
                      {hold.status}
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-slate-400">
                    Hold countdown:{" "}
                    <span className="font-mono font-semibold text-slate-200">{countdown}</span>
                  </p>
                </div>

                {canOverrideBed && (
                  <button
                    type="button"
                    onClick={() => onOverrideBed(session.session_id, hold.hold_id)}
                    className="rounded-lg border border-amber-500 bg-amber-950/60 px-3 py-1.5 text-xs font-semibold text-amber-200 hover:bg-amber-900"
                  >
                    Staff override bed
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
};
