# Vani Voice & Latency Plan (Udit)

> **Scope & Ownership**: This plan covers `/server/voice`, `/web/call`, and the Latency Panel React component for `/web/dashboard`. It does not modify `/server/agent`, `/server/tools`, `/server/db`, `/server/safety`, `/server/knowledge`, `/server/eval`, or `/contracts` without team PR agreement.
>
> **North-Star Metric**: Median `ms_to_first_audio <= 1200 ms` over 20 consecutive turns in `optimized` mode, with `safety` path audio starting `< 500 ms` after utterance end, barge-in flush `<= 100 ms`, and `naive` mode visibly `>= 3x` slower.

---

## 1. Architecture & Latency Budget (`<= 1200 ms` Target)

End-to-end budget from caller VAD speech-end (`t0`) to first audio frame played in browser (`t_audio`):

| Stage | Target (Optimized) | How we hit it |
|---|---:|---|
| VAD endpointing (`endpoint_ms`) | ~280 ms | Browser Silero VAD + server semantic EOT; tuned to 250–350 ms |
| Streaming STT finalization (`stt_final_ms`) | ~120 ms | Persistent STT WebSocket; partial transcripts streamed live |
| Safety check (`safety.check`) | `< 20 ms` | Pure rule check run **first** on every partial and final |
| Speculative agent + LLM TTFT (`llm_ttft_ms`) | ~350 ms | Speculative `agent.handle_turn` started on stable partials; pre-synthesized filler if TTFT > threshold |
| Clause-level TTS TTFB (`tts_ttfb_ms`) | ~220 ms | Persistent TTS WebSocket; flush on first clause boundary (`,`, `.`, `?`, `!`, `।`) |
| Network + client buffer (`network_ms`) | ~110 ms | Binary PCM/Opus frames over WebSocket; immediate AudioWorklet/WebAudio scheduling |
| **Total `ms_to_first_audio`** | **~1100 ms** | Leaves ~100 ms headroom under 1200 ms p50 target |

### Safety-First Order of Operations (Every Partial & Final)
1. Call `safety.check(text, lang)` **first** (`< 20 ms`).
2. If `matched == True`:
   - Cancel any in-flight speculative `agent.handle_turn` task, cancel active TTS stream, and send immediate `flush_audio` control frame to browser (`<= 100 ms`).
   - Stream pre-synthesized fixed audio for `result.response_key` immediately (`< 500 ms` from `t0`).
   - Call `escalate_to_staff(...)` and emit `escalation` + `turn_metrics(path="safety")` events.
   - **Never** invoke the LLM/agent for this turn.
3. Only if `matched == False`: proceed to speculative/final agent execution.

### Speculative Start & Material-Diff Cancellation
- On stable partial transcript (e.g., unchanged window or >= 3 words with no safety match), start `agent.handle_turn` speculatively and buffer/stream clause audio only after commit or speculatively with fast abort.
- When STT emits the final transcript:
  - If normalized text matches closely (token overlap / edit distance within threshold), promote the speculative task without restarting (saves ~250–400 ms).
  - If it differs materially, cancel the speculative task (`task.cancel()`), flush any queued TTS chunks, and start fresh with the final transcript.

### Pre-Synthesized Cached Audio
- At startup (and behind mock audio generator when keys are absent), pre-synthesize and cache PCM/WAV clips in memory for:
  - **Fillers (EN & HI/Hinglish)**: e.g., `"One moment please..."`, `"Let me check that for you."`, `"Ji, ek second..."`, `"Main abhi check karti hoon..."`.
  - **Tool waits**: triggered immediately when `AgentChunk.kind in {"filler", "tool_wait"}` or when LLM TTFT exceeds `FILLER_TIMEOUT_MS` (default `500 ms`).
  - **Safety messages**: one pre-synthesized clip per `response_key` from `safety.check` (`chest_pain_emergency`, `breathing_distress_emergency`, `stroke_emergency`, `severe_bleeding_emergency`, `self_harm_urgent`, `default_urgent`, etc.) in both EN and HI.

### Naive vs. Optimized Mode (Per-Session Toggle)
- **`optimized`** (default): Streaming STT (250–350 ms endpoint), speculative start on stable partials, clause-level TTS flushing, cached fillers on slow TTFT, persistent STT/TTS WebSockets.
- **`naive`**: Wait for final STT transcript (conservative endpoint), wait for full `agent.handle_turn` completion (concatenate all non-filler chunks), synthesize full TTS response before sending first audio byte to client. Emits `turn_metrics.mode = "naive"` for side-by-side dashboard comparison.

---

## 2. First-Hour Benchmark Plan (`/server/voice/BENCHMARKS.md`)

Before locking provider defaults:
1. Benchmark **2 STT/TTS** and **2 LLM** candidates over persistent connections across 20 runs each (EN + Hinglish prompts):
   - **TTS candidates**: e.g., Cartesia Sonic vs ElevenLabs Flash v2.5 (or Deepgram Aura-2), measuring WebSocket TTFB (first audio byte) and clause-flush behavior.
   - **LLM candidates**: e.g., Groq (Llama / Qwen) vs Gemini 2.5 Flash (or OpenAI GPT-4o-mini), measuring TTFT with streaming tokens.
2. Record p50 / p95 TTFB & TTFT, cold vs warm WS connection delta, and Hindi/Hinglish pronunciation quality in `/server/voice/BENCHMARKS.md`.
3. Pick winning defaults via measured data and report findings to Piyush and Aman.

---

## 3. Folder Structure & Deliverables

### `/server/voice`
- `stubs/` — Local interface stubs and mocks for consumed contracts (`safety`, `agent`, `escalate_to_staff`, shared `events`). Replaced by imports from `/contracts` once C1 PR is merged.
- `config.py` — Env-driven settings (`.env` / `.env.example`): `VOICE_STT_PROVIDER`, `VOICE_TTS_PROVIDER`, `VOICE_MODE`, `ENDPOINT_MS`, `FILLER_TIMEOUT_MS`, `USE_MOCK_PROVIDERS`.
- `providers/` — Provider interfaces (`STTProvider`, `TTSProvider`) + persistent WebSocket implementations + zero-key deterministic `mock` implementations (synthetic tone/PCM TTS, scripted/WebSocket-text STT).
- `pipeline.py` — Pipecat-based voice pipeline (with clean transport/audio framing), turn state machine, safety-first gate, speculative execution manager, clause-boundary splitter, barge-in handler (`<= 100 ms`), and naive-mode path.
- `audio_cache.py` — Startup pre-synthesizer and in-memory cache for EN/HI fillers and safety `response_key` audio.
- `proactive.py` — Exposes `voice.say_proactive(session_id, text)` for the payment webhook to speak mid-call safely.
- `metrics.py` — Per-turn timing collector (`t0`, `endpoint_ms`, `stt_final_ms`, `llm_ttft_ms`, `tool_ms`, `tts_ttfb_ms`, `network_ms`, `ms_to_first_audio`) and PII-masked `EventEmitter`.
- `app.py` — FastAPI WebSocket endpoint (`/ws/call/{session_id}`) + `/ws/events` stream + health/mode endpoints.
- `tests/` — Unit & integration tests (20-turn latency harness, safety `< 500 ms` test, barge-in flush test, naive vs optimized assertion, zero-key mock E2E test).

### `/web/call`
- Vite + React + TypeScript browser call client:
  - Mic capture + in-browser Silero VAD (`@ricky0123/vad-web`) to detect speech start (for barge-in) and speech end (`t0 = performance.now()`).
  - Instant-flush Web Audio playback queue (`flush()` stops active source nodes & clears queue in `< 20 ms`, captures `t_audio = performance.now()` on the very first audio frame rendered).
  - Sends client `t0` and `t_audio` (with WebSocket ping/pong clock-offset estimation) to `/server/voice` for accurate `network_ms` and `ms_to_first_audio`.
  - Controls: **Start / End Call**, **Talk to a person** (triggers human escalation), **Optimized / Naive** mode toggle, language indicator (EN / Hinglish).
  - **Mock Phone Panel**: Live SMS drawer showing incoming mock OTP codes and booking confirmations.
  - Optional text-injection dev box (in mock mode) to test without a physical mic if needed.

### `/web/dashboard` (Latency Panel Component Only)
- `LatencyPanel.tsx` (delivered as a self-contained React component consuming `turn_metrics` WebSocket events, integrated into Aman's dashboard via PR):
  - Large live `ms to first audio` hero counter with color threshold (`<= 1200 ms` green, `<= 1800 ms` amber, `> 1800 ms` red).
  - Per-turn stacked horizontal waterfall (`endpoint_ms`, `stt_final_ms`, `llm_ttft_ms`, `tool_ms`, `tts_ttfb_ms`, `network_ms`).
  - Session `p50` / `p95` summary cards (`optimized` vs `naive` side by side) + path badge (`llm` | `fast_path` | `safety`).

---

## 4. Checkpoints Alignment
- **C1**: Agree `/contracts` PR with Piyush & Aman; swap `/server/voice/stubs` imports to `/contracts`; run zero-key mock `"hello"` end-to-end (browser mic/text -> voice -> mock agent -> mock TTS -> browser audio + `turn_metrics` event).
- **C2**: Journey 1 (new-patient registration + booking + `voice.say_proactive` payment confirmation).
- **C3**: Journey 2 (Hinglish rescheduling + barge-in) & Journey 3 (safety `< 500 ms` escalation).
- **C4**: 20-turn latency benchmark verification (`p50 <= 1200 ms`), naive vs optimized comparison (`>= 3x`), demo rehearsal.
