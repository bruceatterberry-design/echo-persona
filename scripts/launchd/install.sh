#!/bin/zsh
# the owner runs this once: always-on Remote Control ("Echo Mac", keeps the Mac awake) + Mon/Wed/Fri 15:30 Echo check-ins.
set -e
for n in com.echopersona.claude-remote com.echopersona.echo-checkin; do
  cp "$HOME/Echo/scripts/launchd/$n.plist" "$HOME/Library/LaunchAgents/$n.plist"
  launchctl bootout "gui/$(id -u)/$n" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/$n.plist"
  echo "installed $n"
done
