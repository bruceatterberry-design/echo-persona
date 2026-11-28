#!/bin/zsh
# Keeps the Mac awake (system sleep and idle sleep) for exactly as long as Echo's core answers, so Echo can always be reached from the tablet
# when the owner is away (hospital Wi-Fi, hotspot). The screen may still turn off. When Echo is not up, the hold is released and the Mac may sleep.
# Env (for tests): HEALTH_URL (default Echo's core), INTERVAL (seconds between checks, default 30).
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8765/health}"
INTERVAL="${INTERVAL:-30}"
pid=""
release() { [[ -n "$pid" ]] && kill "$pid" 2>/dev/null; pid=""; }
trap 'release; exit 0' TERM INT HUP
while true; do
  if curl -s --max-time 4 "$HEALTH_URL" >/dev/null 2>&1; then
    if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
      /usr/bin/caffeinate -i -s -m &      # no sleep while idle, no system sleep (on power), disk stays awake; the display is left alone
      pid=$!
    fi
  else
    release
  fi
  sleep "$INTERVAL"
done
