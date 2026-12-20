#!/bin/zsh
set -e
cd "${0:A:h}"
export PATH="/Applications/Docker.app/Contents/Resources/bin:/opt/homebrew/bin:$PATH"
if [[ ! -f .runtime/telephony/compose.env ]]; then
  phone_address=$(/usr/sbin/ipconfig getifaddr en0 2>/dev/null || true)
  if [[ -z "$phone_address" ]]; then
    phone_address=$(/usr/sbin/ipconfig getifaddr en1 2>/dev/null || true)
  fi
  .venv/bin/python scripts/phone.py configure --address "${phone_address:-127.0.0.1}"
fi
if ! .venv/bin/python scripts/phone.py up; then
  print "Start Docker Desktop or Colima, and start Vani before retrying."
  read "?Press Enter to close."
  exit 1
fi
print "Linphone credentials: .runtime/telephony/linphone-account.txt"
print "Dial 100 after the bridge finishes downloading/loading Whisper."
print "Use scripts/phone.py logs to see readiness."
read "?Press Enter to close. Calls continue until scripts/phone.py down."
