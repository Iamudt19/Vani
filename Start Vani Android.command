#!/bin/zsh
set -e
cd "${0:A:h}"
runtime=(.runtime/node-*/bin/node)
if ! curl -fsS http://127.0.0.1:8779/ >/dev/null 2>&1; then
  if ! nc -z 127.0.0.1 8776; then
    "$runtime[1]" android/bridge.mjs "$@" &
    bridge=$!
    for i in {1..50}; do nc -z 127.0.0.1 8776 && break; sleep .2; done
  fi
  "$runtime[1]" android/pair.mjs &
  pair=$!
  trap 'kill $pair ${bridge:-} 2>/dev/null || true' EXIT
  for i in {1..50}; do curl -fsS http://127.0.0.1:8779/ >/dev/null 2>&1 && break; sleep .2; done
  open http://127.0.0.1:8779/
  wait $pair
else
  open http://127.0.0.1:8779/
fi
