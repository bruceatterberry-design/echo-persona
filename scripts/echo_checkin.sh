#!/bin/zsh
# Big-brother check-in with Echo (the owner OK'd 2026-11-07): Claude chats with Echo, writes a report. Changes NOTHING.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
cd "$HOME/Echo" || exit 1
out="data/checkins/$(date +%Y-%m-%d-%H%M).md"
if ! curl -s -m 5 127.0.0.1:8765/health | grep -q '"core":"ok"'; then
  echo "# Check-in $(date)\n\nEcho's core did not answer /health. Needs a look." > "$out"; exit 0
fi
# don't interrupt the loved one or the owner: skip if someone talked to Echo in the last 20 minutes
recent=$(.venv/bin/python - <<'PY'
import sqlite3, time
c = sqlite3.connect("data/memory.sqlite")
try:
    t = c.execute("select max(ts) from turns where role='user'").fetchone()[0] or 0
except Exception:
    t = 0
print(1 if time.time() - t < 1200 else 0)
PY
)
if [[ "$recent" == 1 ]]; then echo "$(date) skipped: someone was talking with Echo" ; exit 0; fi
.venv/bin/python -I scripts/edim_health.py 3 > "data/checkins/edim-$(date +%F).json" 2>/dev/null || true   # EDIM health (numbers only)
claude -p "$(cat scripts/echo_checkin_prompt.md)" \
  --permission-mode dontAsk \
  --allowedTools "Bash(.venv/bin/python -I scripts/echo_chat.py:*)" "Read(./config/**)" "Read(./data/checkins/**)" "Read(./scripts/echo_chat.py)" \
  > "$out" 2>&1
echo "$(date) wrote $out"
