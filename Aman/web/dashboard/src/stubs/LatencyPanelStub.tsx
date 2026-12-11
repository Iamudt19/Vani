import React from "react";
import type { TurnMetricsPayload } from "./eventsStub";

export interface LatencyPanelProps {
  metrics: TurnMetricsPayload[];
}

/**
 * Slot stub for Udit's Latency Panel component inside /web/dashboard.
 * Swap this import in App.tsx with Udit's real LatencyPanel component once merged.
 */
export const LatencyPanelStub: React.FC<LatencyPanelProps> = ({ metrics }) => {
  const latest = metrics[metrics.length - 1];
  const avgMs =
    metrics.length > 0
      ? Math.round(metrics.reduce((acc, m) => acc + m.ms_to_first_audio, 0) / metrics.length)
      : null;

  return (
    <section
      aria-label="Turn Latency Panel"
      className="rounded-xl border border-slate-700 bg-slate-900 p-4 shadow-sm"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
        <div>
          <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-200">
            Voice Latency Slot (Udit&apos;s Component)
          </h2>
          <p className="text-xs text-slate-400">
            Target first audio ≤ 1200 ms · Stub active until Udit&apos;s component merges
          </p>
        </div>
        {avgMs !== null && (
          <span
            className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${
              avgMs <= 1200
                ? "bg-emerald-950 text-emerald-300 ring-1 ring-emerald-700"
                : "bg-amber-950 text-amber-300 ring-1 ring-amber-700"
            }`}
          >
            Avg {avgMs} ms
          </span>
        )}
      </div>

      {!latest ? (
        <p className="mt-3 text-sm text-slate-400">Waiting for turn_metrics events…</p>
      ) : (
        <div className="mt-3 space-y-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div className="text-2xl font-bold text-cyan-300">
              {latest.ms_to_first_audio} ms{" "}
              <span className="text-xs font-normal text-slate-400">to first audio</span>
            </div>
            <div className="flex gap-2 text-xs">
              <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-slate-200">
                path: {latest.path}
              </span>
              <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-slate-200">
                mode: {latest.mode}
              </span>
            </div>
          </div>

          <dl className="grid grid-cols-3 gap-2 text-xs sm:grid-cols-6">
            <div className="rounded bg-slate-950 p-2">
              <dt className="text-slate-400">Endpoint</dt>
              <dd className="font-mono font-semibold text-slate-100">{latest.endpoint_ms} ms</dd>
            </div>
            <div className="rounded bg-slate-950 p-2">
              <dt className="text-slate-400">STT Final</dt>
              <dd className="font-mono font-semibold text-slate-100">{latest.stt_final_ms} ms</dd>
            </div>
            <div className="rounded bg-slate-950 p-2">
              <dt className="text-slate-400">LLM TTFT</dt>
              <dd className="font-mono font-semibold text-slate-100">{latest.llm_ttft_ms} ms</dd>
            </div>
            <div className="rounded bg-slate-950 p-2">
              <dt className="text-slate-400">Tool</dt>
              <dd className="font-mono font-semibold text-slate-100">{latest.tool_ms} ms</dd>
            </div>
            <div className="rounded bg-slate-950 p-2">
              <dt className="text-slate-400">TTS TTFB</dt>
              <dd className="font-mono font-semibold text-slate-100">{latest.tts_ttfb_ms} ms</dd>
            </div>
            <div className="rounded bg-slate-950 p-2">
              <dt className="text-slate-400">Network</dt>
              <dd className="font-mono font-semibold text-slate-100">{latest.network_ms} ms</dd>
            </div>
          </dl>
        </div>
      )}
    </section>
  );
};
