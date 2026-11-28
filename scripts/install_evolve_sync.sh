#!/bin/zsh
# Run Echo Evolve's dream-sync timer: every 5 minutes launchd starts `python -m evolve timer-tick`, which syncs with the Tower only when the interval in
# config/evolve.json (dream_sync.every_minutes, default 30) has passed AND something is queued. Does nothing if Echo Evolve is off or suspended.
# Undo: launchctl bootout gui/$(id -u)/com.echopersona.evolve-sync && rm ~/Library/LaunchAgents/com.echopersona.evolve-sync.plist
set -euo pipefail
ROOT="${0:A:h:h}"; LABEL=com.echopersona.evolve-sync; P="$HOME/Library/LaunchAgents/$LABEL.plist"
cat > "$P" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$ROOT/.venv/bin/python</string><string>-m</string><string>evolve</string><string>timer-tick</string></array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>300</integer>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
  <key>Nice</key><integer>10</integer>
  <key>StandardOutPath</key><string>$ROOT/logs/evolve-sync.log</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/evolve-sync.log</string>
</dict></plist>
PLIST
plutil -lint -s "$P"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$P"
echo "Echo Evolve dream-sync timer installed (checks every 5 min; syncs per config/evolve.json dream_sync)."
