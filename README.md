# Vani

The React call client uses the CarePlus SQLite demo, Chrome English recognition, local Kokoro and optional Ollama Qwen3 1.7B lookup routing. Use fictional data only. Chrome may send microphone audio online. This is a single-user demo. Mock OTP does not authenticate callers. There is no real transfer, billing, emergency triage or messaging service.

## Local setup

Install Node 22, Python 3.12 and Ollama. From the repo root run

    python3.12 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    curl -fL https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.int8.onnx -o server/voice/voice.onnx
    curl -fL https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin -o server/voice/voices.bin
    ollama pull qwen3:1.7b
    (cd web/call && npm ci && npm run build)

Start Ollama before pulling the model. On macOS open **Start Vani.command** or run `.venv/bin/python server/voice/app.py` and visit http://127.0.0.1:8770. Rebuild after frontend edits. Vite dev proxies /api to port 8770.

Click Start Voice Call. Try “When can I meet a heart specialist?” or “How many ICU beds are vacant?” Expand CarePlus records & voice settings for eight tables, replay, voice and speed. Optimized mode caches recent audio. Naive mode regenerates every reply.

Direct commands immediately persist to server/voice/careplus.sqlite. The first run seeds it automatically. “Book a bed for me” marks the first vacant bed occupied without creating a patient. “Make bed number 2 vacant” unassigns its patient. “Book an appointment with Dr Sharma” picks the next hourly slot. “Cancel appointment A01”, “Change Dr Sharma's consultation fee to 900” and “Add nurse Maya to ICU on night shift” also update data. The model cannot issue SQL.

Run `.venv/bin/python tests/test_care.py` for isolated checks. Set VANI_DB and VANI_PORT for a disposable server. Original staging documentation, Aman experiments and dashboard are separate from the current call runtime.
