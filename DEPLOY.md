# Deploying Vani

## 1. Backend (Render or Railway)

The unified ASGI server entrypoint is `server.agent.unified_app:app`, which wires:
- Piyush's `/server/db`, `/server/tools`, `/server/agent` (including `/webhooks/razorpay`, `/webhooks/simulate-payment`, `/api/agent/turn`, `/api/tools/schemas`, `/api/sessions/{id}`)
- Aman's `/Aman/server/safety` and `/Aman/server/knowledge`
- Udit's `/server/voice` WebSocket & Pipecat runtime (`/ws/call/{session_id}`, `/ws/events`, `/api/voice/proactive`)

### Option A — Render
1. Push this branch / merge to `main`.
2. In Render, choose **New -> Blueprint** and select this repository (`render.yaml` is preconfigured).
3. Copy the assigned `https://<your-app>.onrender.com` URL into `PUBLIC_BASE_URL`.
4. Verify `GET https://<your-app>.onrender.com/health` returns `{"ok": true, ...}`.

### Option B — Railway
1. In Railway, choose **New Project -> Deploy from GitHub repo** (`railway.toml` + `Dockerfile` are preconfigured).
2. Set `MOCK_MODE=true` (or add `GEMINI_API_KEY`, `DEEPGRAM_API_KEY`, `CARTESIA_API_KEY`, `RAZORPAY_KEY_ID`/`SECRET` for live mode).
3. Generate a public domain and verify `/health`.

---

## 2. Frontends on Vercel

### Dashboard (`Aman/web/dashboard`)
1. Import repo in Vercel with **Root Directory** = `Aman/web/dashboard` (Framework: `Vite`).
2. Set Environment Variables:
   - `VITE_WS_URL=wss://<your-backend-domain>/ws/events`
   - `VITE_WEBHOOK_URL=https://<your-backend-domain>/webhooks/simulate-payment`
   - `VITE_ENABLE_MOCK_STREAM=false`
3. Deploy.

### Caller UI (`web/call`)
1. Import repo in Vercel with **Root Directory** = `web/call` (Framework: `Vite`).
2. Note: `web/call/src/hooks/useVoiceCall.ts` currently opens `wss://${window.location.host}/ws/call/${id}` (which uses Vite's dev proxy locally). Because Vercel rewrites do not proxy WebSockets, coordinate a small PR with Udit to read `import.meta.env.VITE_WS_BASE_URL` in `useVoiceCall.ts` (or serve `web/call/dist` behind the same reverse proxy as the backend).
