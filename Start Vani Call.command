#!/bin/zsh
set -e
cd "${0:A:h}"
export PATH="/Applications/Docker.app/Contents/Resources/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ ! -x .venv/bin/python ]]; then
  print "Start Vani first to prepare the Python environment."
  read "?Press Return to close."
  exit 1
fi
if ! /usr/bin/curl -fsS --max-time 2 http://127.0.0.1:8772/api/status >/dev/null; then
  .venv/bin/python scripts/phone.py up
fi
.venv/bin/python scripts/webphone.py
read "?Press Return to close."
