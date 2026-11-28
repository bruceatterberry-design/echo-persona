#!/bin/zsh
# Install the Echo Evolve security supervisor (a separate always-on process). From the moment this finishes, Echo Evolve runs ONLY while the supervisor's heartbeat is
# fresh (fail closed). Echo itself (chat, voice, avatar, memory) does not depend on it. The first supervisor check records the baseline of the guarded files; after that,
# editing any guarded security file (see evolve/protected.py SECURITY_CODE) without `python -m evolve security-rebaseline` (PIN) will suspend Echo Evolve.
# Undo: launchctl bootout gui/$(id -u)/com.echopersona.evolve-supervisor && rm ~/Library/LaunchAgents/com.echopersona.evolve-supervisor.plist data/evolve/protected/supervisor_required
set -euo pipefail
ROOT="${0:A:h:h}"; LABEL=com.echopersona.evolve-supervisor; P="$HOME/Library/LaunchAgents/$LABEL.plist"
cat > "$P" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$ROOT/.venv/bin/python</string><string>-m</string><string>evolve</string><string>supervisor</string></array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>Nice</key><integer>10</integer>
  <key>StandardOutPath</key><string>$ROOT/logs/evolve-supervisor.log</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/evolve-supervisor.log</string>
</dict></plist>
PLIST
plutil -lint -s "$P"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$P"
for i in 1 2 3 4 5 6; do sleep 2; [ -f "$ROOT/data/evolve/protected/heartbeat.json" ] && break; done
[ -f "$ROOT/data/evolve/protected/heartbeat.json" ] || { echo "supervisor did not start; NOT marking it required"; exit 1; }
touch "$ROOT/data/evolve/protected/supervisor_required"; chmod 600 "$ROOT/data/evolve/protected/supervisor_required"
echo "Supervisor running; Echo Evolve is now fail-closed on it."
