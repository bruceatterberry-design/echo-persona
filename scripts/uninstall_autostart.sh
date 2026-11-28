#!/bin/zsh
# Undo install_autostart.sh. Does not touch any recordings, photos, memories or models.
for label in com.echopersona.core com.echopersona.stt com.echopersona.voice-vui com.echopersona.ollama; do
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null; rm -f ~/Library/LaunchAgents/$label.plist && echo "removed $label"
done
osascript -e 'tell application "System Events" to if exists login item "Echo" then delete login item "Echo"' >/dev/null && echo "removed login item"
rm -rf /Applications/Echo.app && echo "removed /Applications/Echo.app"
