#!/bin/zsh
# Make Echo start by himself: 4 per-user LaunchAgents (Ollama, the owner's voice, speech recognition, Echo Core) that start at login
# and restart if they crash, a "Echo" app in /Applications, and a login item that opens his window.
# Everything listens on 127.0.0.1 only. Undo with scripts/uninstall_autostart.sh.
set -e
ROOT="${0:A:h:h}"; LA=~/Library/LaunchAgents; UIDN=$(id -u); UV=/opt/homebrew/bin/uv
mkdir -p "$LA" "$ROOT/logs"

agent() {  # label, workdir, env-xml, program args...
  local label=$1 wd=$2 envxml=$3; shift 3
  local args=""; for a in "$@"; do args+="<string>$a</string>"; done
  cat > "$LA/$label.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array>$args</array>
  <key>WorkingDirectory</key><string>$wd</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>$envxml
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$ROOT/logs/$label.log</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/$label.log</string>
</dict></plist>
PLIST
  plutil -lint -s "$LA/$label.plist"
  launchctl bootout "gui/$UIDN/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$UIDN" "$LA/$label.plist"
  echo "  started $label"
}

kv() { echo "<key>$1</key><string>$2</string>"; }
agent com.echopersona.ollama "$ROOT" "$(kv OLLAMA_HOST 127.0.0.1:11434)$(kv OLLAMA_FLASH_ATTENTION 1)$(kv OLLAMA_KV_CACHE_TYPE q8_0)$(kv OLLAMA_CONTEXT_LENGTH 8704)$(kv LLAMA_ARG_CHECKPOINT_MIN_SPACING_NT 64)$(kv LLAMA_ARG_CTX_CHECKPOINTS 16)$(kv LLAMA_ARG_CACHE_RAM 1024)$(kv OLLAMA_KEEP_ALIVE 24h)" \
  /opt/homebrew/opt/ollama/bin/ollama serve
agent com.echopersona.voice-vui "$ROOT/tts_vui" "$(kv VUI_TELEMETRY 0)" \
  "$UV" run --frozen python service.py     # Echo's voice: Vui Nano cloned from the owner's own recordings (the old Qwen3-TTS voice was removed 2026-11-19)
agent com.echopersona.stt "$ROOT/tts" "$(kv HF_HUB_OFFLINE 1)$(kv HF_HUB_DISABLE_TELEMETRY 1)" \
  "$UV" run --frozen python stt_service.py
agent com.echopersona.core "$ROOT" "$(kv PYTHONPATH "$ROOT")" \
  "$UV" run --frozen python -m core.server

# Keep the Mac awake (system and idle sleep, not the screen) for exactly as long as Echo's core answers, so the tablet can reach him when the owner is away.
agent com.echopersona.awake "$ROOT" "" /bin/zsh "$ROOT/scripts/keep_awake.sh"

# The Echo app: waits until Echo is awake, then opens his window full-screen (Chrome app window, own profile).
APP=/Applications/Echo.app
rm -rf "$APP"
osacompile -o "$APP" -e "do shell script quoted form of \"$ROOT/scripts/open_echo.sh\" & \" > /dev/null 2>&1 &\""
"$ROOT/scripts/set_app_icon.sh"   # the owner's face as the icon
echo "  created $APP"

# Open Echo's window at login.
osascript -e 'tell application "System Events" to if not (exists login item "Echo") then make login item at end with properties {path:"'"$APP"'", hidden:false}' >/dev/null
echo "  added login item: Echo"
