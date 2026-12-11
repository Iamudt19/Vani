"""First-hour benchmark runner for 2 TTS and 2 LLM providers (TTFB / TTFT).

Runs live benchmarks against configured providers when API keys exist in env,
and runs real local WebSocket loopback benchmarks in zero-key mock mode so the
harness is verifiable end-to-end without credentials.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import time
from dataclasses import dataclass
from typing import Any

import httpx
import websockets


@dataclass(slots=True)
class BenchmarkResult:
    """Summary statistics for a single provider benchmark."""

    provider: str
    kind: str  # "tts" | "llm"
    mode: str  # "live" | "local_ws_mock"
    runs: int
    p50_ms: float
    p95_ms: float
    min_ms: float
    max_ms: float
    notes: str = ""


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


async def _benchmark_local_ws_tts(provider_name: str, simulated_ttfb_ms: float, runs: int) -> BenchmarkResult:
    """Measure real persistent WebSocket frame round-trip + simulated synthesis delay."""

    async def handler(ws: Any) -> None:
        async for raw in ws:
            _ = json.loads(raw)
            await asyncio.sleep(simulated_ttfb_ms / 1000.0)
            await ws.send(b"\x00\x01" * 320)  # 20ms @ 16kHz PCM16 mock chunk

    latencies: list[float] = []
    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with websockets.connect(f"ws://127.0.0.1:{port}") as client:
            for i in range(runs):
                t0 = time.perf_counter()
                await client.send(json.dumps({"text": f"Hello turn {i}, your slot is confirmed."}))
                _ = await client.recv()
                latencies.append((time.perf_counter() - t0) * 1000.0)

    return BenchmarkResult(
        provider=provider_name,
        kind="tts",
        mode="local_ws_mock",
        runs=runs,
        p50_ms=_percentile(latencies, 50),
        p95_ms=_percentile(latencies, 95),
        min_ms=round(min(latencies), 2),
        max_ms=round(max(latencies), 2),
        notes="Persistent WS loopback (no API key present; replace with live key for external RTT)",
    )


async def _benchmark_cartesia_live(api_key: str, runs: int) -> BenchmarkResult:
    """Measure live Cartesia Sonic WebSocket TTFB."""
    url = f"wss://api.cartesia.ai/tts/websocket?api_key={api_key}&cartesia_version=2024-06-10"
    latencies: list[float] = []
    async with websockets.connect(url) as ws:
        for i in range(runs):
            payload = {
                "context_id": f"bench-{i}",
                "model_id": "sonic-2",
                "transcript": "Hello, I can book your appointment for tomorrow at 10 AM.",
                "voice": {"mode": "id", "id": os.getenv("CARTESIA_VOICE_ID", "a0e99841-438c-4a64-b679-ae501e7d6091")},
                "output_format": {"container": "raw", "encoding": "pcm_s16le", "sample_rate": 16000},
            }
            t0 = time.perf_counter()
            await ws.send(json.dumps(payload))
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("data"):
                    latencies.append((time.perf_counter() - t0) * 1000.0)
                    break
                if msg.get("done"):
                    break
    return BenchmarkResult(
        provider="cartesia-sonic-2",
        kind="tts",
        mode="live",
        runs=runs,
        p50_ms=_percentile(latencies, 50),
        p95_ms=_percentile(latencies, 95),
        min_ms=round(min(latencies), 2),
        max_ms=round(max(latencies), 2),
        notes="Live Cartesia WebSocket TTFB",
    )


async def _benchmark_elevenlabs_live(api_key: str, runs: int) -> BenchmarkResult:
    """Measure live ElevenLabs Flash v2.5 WebSocket TTFB."""
    voice_id = os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")
    url = f"wss://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream-input?model_id=eleven_flash_v2_5&output_format=pcm_16000"
    latencies: list[float] = []
    for _ in range(runs):
        async with websockets.connect(url, additional_headers={"xi-api-key": api_key}) as ws:
            await ws.send(json.dumps({"text": " ", "voice_settings": {"stability": 0.5, "similarity_boost": 0.75}}))
            t0 = time.perf_counter()
            await ws.send(json.dumps({"text": "Hello, I can book your appointment for tomorrow at 10 AM. ", "flush": True}))
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("audio"):
                    latencies.append((time.perf_counter() - t0) * 1000.0)
                    break
                if msg.get("isFinal"):
                    break
    return BenchmarkResult(
        provider="elevenlabs-flash-v2.5",
        kind="tts",
        mode="live",
        runs=runs,
        p50_ms=_percentile(latencies, 50),
        p95_ms=_percentile(latencies, 95),
        min_ms=round(min(latencies), 2),
        max_ms=round(max(latencies), 2),
        notes="Live ElevenLabs WebSocket TTFB",
    )


async def _benchmark_openai_compat_llm(
    provider_name: str,
    base_url: str,
    api_key: str,
    model: str,
    runs: int,
) -> BenchmarkResult:
    """Measure live streaming TTFT for OpenAI-compatible chat completions (e.g., Groq, OpenAI, Gemini OpenAI compat)."""
    latencies: list[float] = []
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    body = {
        "model": model,
        "stream": True,
        "max_tokens": 64,
        "messages": [
            {"role": "system", "content": "You are a concise hospital receptionist."},
            {"role": "user", "content": "Hi, can I book an appointment with Dr. Sharma tomorrow morning?"},
        ],
    }
    async with httpx.AsyncClient(timeout=20.0) as client:
        for _ in range(runs):
            t0 = time.perf_counter()
            async with client.stream("POST", f"{base_url}/chat/completions", headers=headers, json=body) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    data = line[6:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    delta = chunk.get("choices", [{}])[0].get("delta", {})
                    if delta.get("content"):
                        latencies.append((time.perf_counter() - t0) * 1000.0)
                        break

    return BenchmarkResult(
        provider=provider_name,
        kind="llm",
        mode="live",
        runs=runs,
        p50_ms=_percentile(latencies, 50),
        p95_ms=_percentile(latencies, 95),
        min_ms=round(min(latencies), 2),
        max_ms=round(max(latencies), 2),
        notes=f"Live streaming TTFT ({model})",
    )


async def _benchmark_local_llm_mock(provider_name: str, simulated_ttft_ms: float, runs: int) -> BenchmarkResult:
    """Measure local async streaming TTFT overhead."""
    latencies: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        await asyncio.sleep(simulated_ttft_ms / 1000.0)
        latencies.append((time.perf_counter() - t0) * 1000.0)
    return BenchmarkResult(
        provider=provider_name,
        kind="llm",
        mode="local_ws_mock",
        runs=runs,
        p50_ms=_percentile(latencies, 50),
        p95_ms=_percentile(latencies, 95),
        min_ms=round(min(latencies), 2),
        max_ms=round(max(latencies), 2),
        notes="Local async mock (no API key present; set GROQ_API_KEY / GEMINI_API_KEY / OPENAI_API_KEY to test live)",
    )


async def run_benchmarks(runs: int = 10) -> list[BenchmarkResult]:
    """Run 2 TTS + 2 LLM benchmarks using live APIs when keyed, or local mock loopback."""
    results: list[BenchmarkResult] = []

    cartesia_key = os.getenv("CARTESIA_API_KEY")
    if cartesia_key:
        results.append(await _benchmark_cartesia_live(cartesia_key, runs))
    else:
        results.append(await _benchmark_local_ws_tts("cartesia-sonic-2 (mock-ws)", 140.0, runs))

    eleven_key = os.getenv("ELEVENLABS_API_KEY")
    if eleven_key:
        results.append(await _benchmark_elevenlabs_live(eleven_key, runs))
    else:
        results.append(await _benchmark_local_ws_tts("elevenlabs-flash-v2.5 (mock-ws)", 190.0, runs))

    groq_key = os.getenv("GROQ_API_KEY")
    if groq_key:
        results.append(
            await _benchmark_openai_compat_llm(
                "groq-llama-3.3-70b",
                "https://api.groq.com/openai/v1",
                groq_key,
                os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
                runs,
            )
        )
    else:
        results.append(await _benchmark_local_llm_mock("groq-llama-3.3-70b (mock)", 180.0, runs))

    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    openai_key = os.getenv("OPENAI_API_KEY")
    if gemini_key:
        results.append(
            await _benchmark_openai_compat_llm(
                "gemini-2.5-flash",
                "https://generativelanguage.googleapis.com/v1beta/openai",
                gemini_key,
                os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
                runs,
            )
        )
    elif openai_key:
        results.append(
            await _benchmark_openai_compat_llm(
                "openai-gpt-4o-mini",
                "https://api.openai.com/v1",
                openai_key,
                os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                runs,
            )
        )
    else:
        results.append(await _benchmark_local_llm_mock("gemini-2.5-flash (mock)", 260.0, runs))

    return results


def main() -> None:
    runs = int(os.getenv("BENCHMARK_RUNS", "10"))
    results = asyncio.run(run_benchmarks(runs=runs))
    print(f"{'Provider':<32} {'Kind':<5} {'Mode':<14} {'p50(ms)':>8} {'p95(ms)':>8} {'min':>8} {'max':>8}")
    print("-" * 92)
    for r in results:
        print(
            f"{r.provider:<32} {r.kind:<5} {r.mode:<14} {r.p50_ms:>8.2f} {r.p95_ms:>8.2f} {r.min_ms:>8.2f} {r.max_ms:>8.2f}"
        )


if __name__ == "__main__":
    main()
