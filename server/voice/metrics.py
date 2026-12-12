"""Per-turn latency instrumentation tracking first audio, useful result, and interruption stop."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .stubs.types import EventBus, TurnMetricsPayload, TurnPath, VoiceMode


@dataclass(slots=True)
class TurnTimingState:
    """High-resolution monotonic timestamps (ms) for a single caller turn."""

    turn_id: str
    mode: VoiceMode
    path: TurnPath = "llm"
    t0_mono_ms: float = field(default_factory=lambda: time.perf_counter() * 1000.0)
    t0_client_ms: float | None = None
    t_endpoint_ms: float | None = None
    t_stt_final_ms: float | None = None
    t_agent_start_ms: float | None = None
    t_llm_first_token_ms: float | None = None
    t_tool_start_ms: float | None = None
    t_tool_end_ms: float | None = None
    t_useful_result_ms: float | None = None
    t_tts_start_ms: float | None = None
    t_tts_first_byte_ms: float | None = None
    t_server_send_first_audio_ms: float | None = None
    t_client_first_audio_ms: float | None = None
    interruption_stop_ms: float = 0.0
    first_audio_sent: bool = False
    emitted: bool = False

    def to_payload(self) -> TurnMetricsPayload:
        t0 = self.t0_mono_ms
        endpoint_ms = max(0.0, (self.t_endpoint_ms - t0) if self.t_endpoint_ms is not None else 0.0)

        stt_anchor = self.t_endpoint_ms if self.t_endpoint_ms is not None else t0
        stt_final_ms = max(
            0.0, (self.t_stt_final_ms - stt_anchor) if self.t_stt_final_ms is not None else 0.0
        )

        llm_anchor = self.t_agent_start_ms if self.t_agent_start_ms is not None else stt_anchor
        llm_ttft_ms = max(
            0.0,
            (self.t_llm_first_token_ms - llm_anchor) if self.t_llm_first_token_ms is not None else 0.0,
        )

        tool_ms = max(
            0.0,
            (self.t_tool_end_ms - self.t_tool_start_ms)
            if (self.t_tool_end_ms is not None and self.t_tool_start_ms is not None)
            else 0.0,
        )

        tts_ttfb_ms = max(
            0.0,
            (self.t_tts_first_byte_ms - self.t_tts_start_ms)
            if (self.t_tts_first_byte_ms is not None and self.t_tts_start_ms is not None)
            else 0.0,
        )

        if (
            self.t_client_first_audio_ms is not None
            and self.t0_client_ms is not None
            and self.t_server_send_first_audio_ms is not None
        ):
            client_total = max(0.0, self.t_client_first_audio_ms - self.t0_client_ms)
            server_total = max(0.0, self.t_server_send_first_audio_ms - t0)
            network_ms = max(0.0, client_total - server_total)
            ms_to_first_audio = client_total
        elif self.t_server_send_first_audio_ms is not None:
            network_ms = 0.0
            ms_to_first_audio = max(0.0, self.t_server_send_first_audio_ms - t0)
        else:
            network_ms = 0.0
            ms_to_first_audio = round(
                endpoint_ms + stt_final_ms + llm_ttft_ms + tool_ms + tts_ttfb_ms, 2
            )

        useful_ms = (
            max(0.0, self.t_useful_result_ms - t0)
            if self.t_useful_result_ms is not None
            else ms_to_first_audio
        )

        return TurnMetricsPayload(
            turn_id=self.turn_id,
            endpoint_ms=round(endpoint_ms, 2),
            stt_final_ms=round(stt_final_ms, 2),
            llm_ttft_ms=round(llm_ttft_ms, 2),
            tool_ms=round(tool_ms, 2),
            tts_ttfb_ms=round(tts_ttfb_ms, 2),
            network_ms=round(network_ms, 2),
            ms_to_first_audio=round(ms_to_first_audio, 2),
            mode=self.mode,
            path=self.path,
            time_to_useful_result_ms=round(useful_ms, 2),
            interruption_stop_ms=round(self.interruption_stop_ms, 2),
        )


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


class TurnMetricsCollector:
    """Stores per-turn metrics, computes p50/p95 summaries, and emits turn_metrics events."""

    def __init__(self, event_bus: EventBus) -> None:
        self._bus = event_bus
        self._records: list[dict[str, Any]] = []
        self._interruption_stops: list[float] = []

    @property
    def records(self) -> list[dict[str, Any]]:
        return list(self._records)

    def record_interruption_stop(self, stop_ms: float) -> None:
        self._interruption_stops.append(round(stop_ms, 2))

    async def finalize_and_emit(
        self, session_id: str, timing: TurnTimingState
    ) -> TurnMetricsPayload:
        payload = timing.to_payload()
        data = {
            "turn_id": payload.turn_id,
            "endpoint_ms": payload.endpoint_ms,
            "stt_final_ms": payload.stt_final_ms,
            "llm_ttft_ms": payload.llm_ttft_ms,
            "tool_ms": payload.tool_ms,
            "tts_ttfb_ms": payload.tts_ttfb_ms,
            "network_ms": payload.network_ms,
            "ms_to_first_audio": payload.ms_to_first_audio,
            "time_to_useful_result_ms": payload.time_to_useful_result_ms,
            "interruption_stop_ms": payload.interruption_stop_ms,
            "mode": payload.mode,
            "path": payload.path,
        }
        if not timing.emitted:
            timing.emitted = True
            self._records.append({"session_id": session_id, **data})
            await self._bus.emit(session_id, "turn_metrics", data)
        else:
            for rec in reversed(self._records):
                if rec["session_id"] == session_id and rec["turn_id"] == payload.turn_id:
                    rec.update(data)
                    break
            await self._bus.emit(session_id, "turn_metrics", data)
        return payload

    def summary(self, *, session_id: str | None = None) -> dict[str, Any]:
        filtered = [
            r for r in self._records if session_id is None or r.get("session_id") == session_id
        ]
        opt = [float(r["ms_to_first_audio"]) for r in filtered if r.get("mode") == "optimized"]
        naive = [float(r["ms_to_first_audio"]) for r in filtered if r.get("mode") == "naive"]
        useful = [float(r.get("time_to_useful_result_ms", r["ms_to_first_audio"])) for r in filtered]
        all_vals = [float(r["ms_to_first_audio"]) for r in filtered]
        return {
            "count": len(filtered),
            "p50_ms": _percentile(all_vals, 50),
            "p95_ms": _percentile(all_vals, 95),
            "useful_result_p50_ms": _percentile(useful, 50),
            "interruption_stop_p50_ms": _percentile(self._interruption_stops, 50),
            "optimized": {
                "count": len(opt),
                "p50_ms": _percentile(opt, 50),
                "p95_ms": _percentile(opt, 95),
            },
            "naive": {
                "count": len(naive),
                "p50_ms": _percentile(naive, 50),
                "p95_ms": _percentile(naive, 95),
            },
        }
