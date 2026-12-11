import React, { useEffect, useMemo, useState } from "react";
import "./LatencyPanel.css";

export interface TurnMetricsEvent {
  type?: "turn_metrics";
  session_id: string;
  ts: number;
  seq: number;
  turn_id: string;
  endpoint_ms: number;
  stt_final_ms: number;
  llm_ttft_ms: number;
  tool_ms: number;
  tts_ttfb_ms: number;
  network_ms: number;
  ms_to_first_audio: number;
  time_to_useful_result_ms?: number;
  interruption_stop_ms?: number;
  mode: "optimized" | "naive";
  path: "llm" | "fast_path" | "safety";
}

export interface LatencyPanelProps {
  /** Pass turns directly from parent dashboard state, or omit to stream from wsUrl. */
  turns?: TurnMetricsEvent[];
  /** Alias matching Aman's LatencyPanelStub prop name (`metrics`). */
  metrics?: TurnMetricsEvent[];
  /** Optional WebSocket URL when component manages its own /ws/events feed. */
  wsUrl?: string;
  /** Optional target threshold in ms (default 1200). */
  targetMs?: number;
}

function percentile(values: number[], pct: number): number {
  if (values.length === 0) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.min(
    sorted.length - 1,
    Math.max(0, Math.round((pct / 100) * (sorted.length - 1)))
  );
  return Math.round(sorted[idx]);
}

const STAGE_META = [
  { key: "endpoint_ms", label: "Endpoint", color: "#6366f1" },
  { key: "stt_final_ms", label: "STT", color: "#0ea5e9" },
  { key: "llm_ttft_ms", label: "LLM TTFT", color: "#14b8a6" },
  { key: "tool_ms", label: "Tool", color: "#f59e0b" },
  { key: "tts_ttfb_ms", label: "TTS TTFB", color: "#ec4899" },
  { key: "network_ms", label: "Network", color: "#8b5cf6" },
] as const;

export const LatencyPanel: React.FC<LatencyPanelProps> = ({
  turns: externalTurns,
  metrics: aliasMetrics,
  wsUrl,
  targetMs = 1200,
}) => {
  const [internalTurns, setInternalTurns] = useState<TurnMetricsEvent[]>([]);
  const providedTurns = externalTurns ?? aliasMetrics;

  useEffect(() => {
    if (providedTurns !== undefined) return;
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const target = wsUrl ?? `${proto}//${window.location.host}/ws/events`;
    const ws = new WebSocket(target);

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(String(ev.data)) as TurnMetricsEvent;
        if (msg.type !== "turn_metrics") return;
        setInternalTurns((prev) => {
          const idx = prev.findIndex(
            (t) => t.session_id === msg.session_id && t.turn_id === msg.turn_id
          );
          if (idx >= 0) {
            const copy = [...prev];
            copy[idx] = msg;
            return copy;
          }
          return [...prev, msg];
        });
      } catch {
        // Ignore malformed events
      }
    };

    return () => ws.close();
  }, [providedTurns, wsUrl]);

  const turns = providedTurns ?? internalTurns;
  const latest = turns.length > 0 ? turns[turns.length - 1] : null;

  const stats = useMemo(() => {
    const all = turns.map((t) => t.ms_to_first_audio);
    const opt = turns.filter((t) => t.mode === "optimized").map((t) => t.ms_to_first_audio);
    const naive = turns.filter((t) => t.mode === "naive").map((t) => t.ms_to_first_audio);

    const optP50 = percentile(opt, 50);
    const naiveP50 = percentile(naive, 50);
    const speedup = optP50 > 0 && naiveP50 > 0 ? (naiveP50 / optP50).toFixed(1) : null;

    return {
      sessionP50: percentile(all, 50),
      sessionP95: percentile(all, 95),
      optCount: opt.length,
      optP50,
      optP95: percentile(opt, 95),
      naiveCount: naive.length,
      naiveP50,
      naiveP95: percentile(naive, 95),
      speedup,
    };
  }, [turns]);

  const maxTurnTotal = useMemo(() => {
    return Math.max(targetMs * 1.5, ...turns.map((t) => t.ms_to_first_audio), 1);
  }, [turns, targetMs]);

  const latestMs = latest ? Math.round(latest.ms_to_first_audio) : null;
  const heroTone =
    latestMs === null
      ? "idle"
      : latestMs <= targetMs
        ? "good"
        : latestMs <= targetMs * 1.5
          ? "warn"
          : "bad";

  return (
    <section className="vani-latency-panel" aria-label="Voice Latency Panel">
      <div className="vlp-top">
        <div className={`vlp-hero vlp-hero-${heroTone}`}>
          <span className="vlp-hero-label">MS TO FIRST AUDIO (LIVE)</span>
          <div className="vlp-hero-value">
            {latestMs !== null ? `${latestMs}` : "—"}
            <span className="vlp-hero-unit">ms</span>
          </div>
          <div className="vlp-hero-meta">
            {latest ? (
              <>
                <span className={`vlp-tag vlp-tag-${latest.mode}`}>{latest.mode}</span>
                <span className={`vlp-tag vlp-path-${latest.path}`}>{latest.path}</span>
                <span>Target &le; {targetMs} ms</span>
              </>
            ) : (
              <span>Waiting for first voice turn...</span>
            )}
          </div>
        </div>

        <div className="vlp-compare-grid">
          <div className="vlp-stat-card">
            <span className="vlp-card-title">Session Overall ({turns.length} turns)</span>
            <div className="vlp-card-metrics">
              <div>
                <small>p50</small>
                <strong>{stats.sessionP50} ms</strong>
              </div>
              <div>
                <small>p95</small>
                <strong>{stats.sessionP95} ms</strong>
              </div>
            </div>
          </div>

          <div className="vlp-stat-card vlp-card-opt">
            <span className="vlp-card-title">Optimized ({stats.optCount})</span>
            <div className="vlp-card-metrics">
              <div>
                <small>p50</small>
                <strong>{stats.optP50} ms</strong>
              </div>
              <div>
                <small>p95</small>
                <strong>{stats.optP95} ms</strong>
              </div>
            </div>
          </div>

          <div className="vlp-stat-card vlp-card-naive">
            <span className="vlp-card-title">
              Naive ({stats.naiveCount}) {stats.speedup ? `· ${stats.speedup}x slower` : ""}
            </span>
            <div className="vlp-card-metrics">
              <div>
                <small>p50</small>
                <strong>{stats.naiveP50} ms</strong>
              </div>
              <div>
                <small>p95</small>
                <strong>{stats.naiveP95} ms</strong>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div className="vlp-legend">
        {STAGE_META.map((s) => (
          <span key={s.key} className="vlp-legend-item">
            <i style={{ backgroundColor: s.color }} />
            {s.label}
          </span>
        ))}
      </div>

      <div className="vlp-waterfall">
        {turns.length === 0 ? (
          <div className="vlp-empty">No turn metrics recorded yet.</div>
        ) : (
          turns
            .slice(-20)
            .reverse()
            .map((t) => (
              <div key={`${t.session_id}-${t.turn_id}`} className="vlp-row">
                <div className="vlp-row-label">
                  <span className="vlp-turn-id">{t.turn_id}</span>
                  <span className={`vlp-tag vlp-tag-${t.mode}`}>{t.mode}</span>
                  <span className={`vlp-tag vlp-path-${t.path}`}>{t.path}</span>
                </div>
                <div className="vlp-bar-track">
                  {STAGE_META.map((stage) => {
                    const val = Number(t[stage.key] || 0);
                    const pct = Math.max(0, (val / maxTurnTotal) * 100);
                    if (pct <= 0) return null;
                    return (
                      <div
                        key={stage.key}
                        className="vlp-bar-seg"
                        style={{ width: `${pct}%`, backgroundColor: stage.color }}
                        title={`${stage.label}: ${Math.round(val)} ms`}
                      />
                    );
                  })}
                </div>
                <div className="vlp-row-total">{Math.round(t.ms_to_first_audio)} ms</div>
              </div>
            ))
        )}
      </div>
    </section>
  );
};

export default LatencyPanel;
