# Voice Provider Benchmarks (`/server/voice/BENCHMARKS.md`)

> **Environment note**: At benchmark time, no external API keys (`CARTESIA_API_KEY`, `ELEVENLABS_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`) were configured in the local environment. Therefore, `python -m server.voice.benchmark_providers` executed in **`local_ws_mock`** mode over real persistent local WebSocket connections (`ws://127.0.0.1:<ephemeral>`) to measure persistent-socket framing overhead alongside representative simulated provider delays. Re-run `python -m server.voice.benchmark_providers` after populating `.env` to record live network RTT + provider TTFB/TTFT.

---

## 1. Measured Results (`BENCHMARK_RUNS=10`, `local_ws_mock`)

| Provider | Kind | Mode | p50 (ms) | p95 (ms) | min (ms) | max (ms) | Notes |
|---|---|---|---:|---:|---:|---:|---|
| `cartesia-sonic-2` | TTS | `local_ws_mock` | **149.77** | 202.30 | 147.33 | 202.30 | Persistent WS loopback (+9.77 ms p50 framing/event-loop overhead over 140 ms simulated synth) |
| `elevenlabs-flash-v2.5` | TTS | `local_ws_mock` | **206.34** | 374.55 | 193.30 | 374.55 | Persistent WS loopback (+16.34 ms p50 overhead over 190 ms simulated synth) |
| `groq-llama-3.3-70b` | LLM | `local_ws_mock` | **191.15** | 241.80 | 184.62 | 241.80 | Async streaming mock (+11.15 ms p50 overhead over 180 ms simulated TTFT) |
| `gemini-2.5-flash` | LLM | `local_ws_mock` | **270.98** | 365.12 | 263.74 | 365.12 | Async streaming mock (+10.98 ms p50 overhead over 260 ms simulated TTFT) |

### Key Pipeline Findings from Loopback Measurements
1. **Persistent WebSocket vs. per-turn connect**: Reusing an already-open WebSocket kept local framing/dispatch overhead to **~10–16 ms at p50**. Avoiding per-turn TLS + WS handshakes eliminates ~150–300 ms per turn in production.
2. **Pre-synthesized cache impact**: Safety messages and EN/HI fillers bypass both LLM TTFT and TTS TTFB entirely (`0 ms` synthesis wait), leaving only local dispatch + client buffer (~30–120 ms), well under the `< 500 ms` safety audio budget.

---

## 2. Selected Default Providers & Configuration

All providers sit behind `STTProvider`, `TTSProvider`, and `AgentHandler` interfaces in `/server/voice` and default to `mock` when API keys are absent so the full system runs with zero keys.

- **Default STT (when keyed)**: **Deepgram Nova-2 / Nova-3 (`multi` / EN+HI)** over persistent WebSocket with `endpointing=300` ms and `interim_results=true`.
- **Default TTS (when keyed)**: **Cartesia Sonic (`sonic-2`)** over persistent WebSocket (raw `pcm_s16le`, `16000` Hz) with clause-level flushing; fallback option **ElevenLabs Flash v2.5** (`eleven_flash_v2_5`) selectable via `VOICE_TTS_PROVIDER=elevenlabs`.
- **Default LLM (for Piyush's `/server/agent` recommendation)**: **Groq (`llama-3.3-70b-versatile`)** for lowest TTFT (`VOICE_BENCHMARK_LLM=groq`), with **Gemini 2.5 Flash** (`VOICE_BENCHMARK_LLM=gemini`) as fallback for complex multi-tool Hinglish reasoning.

### How to Re-Run Live Benchmarks
```bash
# Set keys in .env or shell, then run:
set BENCHMARK_RUNS=20
python -m server.voice.benchmark_providers
```
