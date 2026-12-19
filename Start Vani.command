#!/bin/zsh
set -e
cd "${0:A:h}"
export PATH="/opt/homebrew/bin:$HOME/.local/bin:$PATH"
if command -v ollama >/dev/null 2>&1; then
if ! ollama list >/dev/null 2>&1; then
  ollama serve >/dev/null 2>&1 &
  sleep 2
fi
if ! ollama list | grep -q 'qwen3:1.7b'; then
  ollama pull qwen3:1.7b
fi
fi
if [[ ! -f web/call/dist/index.html ]]; then
  (cd web/call && npm ci && npm run build)
fi
( for n in {1..40}; do
    if curl -fs http://127.0.0.1:8770/api/records >/dev/null; then
      open -a "Google Chrome" http://127.0.0.1:8770/
      break
    fi
    sleep .5
  done ) &
exec .venv/bin/python scripts/run_local.py
