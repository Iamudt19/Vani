# Cassette Labs PS-01 (CodeRed'26) — Aman's Modules

Voice-first AI hospital receptionist: deterministic safety (`<20 ms`), grounded hospital knowledge, live WebSocket operations dashboard, automated 65-scenario eval suite, and system documentation.

## Quick Start (Zero API Keys Required)

### 1. Environment
Copy `.env.example` to `.env` (defaults to `MOCK_MODE=true` and `VITE_ENABLE_MOCK_STREAM=true`).

### 2. Run One-Command Eval Suite (65 Scenarios + Report)
```bash
python -m server.eval.run_all
```
Generates `server/eval/reports/eval_report.md` and `server/eval/reports/eval_report.json`.

### 3. Run Unit Tests
```bash
python -m unittest discover -s server/eval/tests -v
```

### 4. Run Live Dashboard (`/web/dashboard`)
```bash
cd web/dashboard
npm install
npm run dev
```
Supports both live WebSocket (`VITE_WS_URL`) and built-in Mock Stream mode with Journey 1–3 replay, hold countdown timers, **Simulate payment success**, **Staff override bed**, escalation handoff packets, append-only audit log, keyboard navigation, and Large Text Mode.

## Documents
- [System Architecture & Mermaid Diagram](docs/architecture.md)
- [AI Boundary Table](docs/ai_boundaries.md)
- [Product Brief](docs/product_brief.md)
- [3-Minute Demo Script](docs/demo_script.md)
- [Hindi & Hinglish Lexicon Validation Sheet](docs/hindi_lexicon_review.md)
