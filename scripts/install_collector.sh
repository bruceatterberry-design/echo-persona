#!/bin/zsh
# Build (if needed) and install Echo Collector on the Android phone plugged in by USB.
set -e
ROOT="${0:A:h:h}"; ADB=~/Library/Android/sdk/platform-tools/adb; APK="$ROOT/collector-android/app/build/outputs/apk/debug/app-debug.apk"
if [[ ! -f "$APK" ]]; then (cd "$ROOT/collector-android" && JAVA_HOME=/opt/homebrew/opt/openjdk@17 ./gradlew -q assembleDebug); fi
STATE=$($ADB get-state 2>/dev/null || true)
[[ "$STATE" == "device" ]] || { echo "No phone ready. Plug it in, turn on USB debugging, and tap Allow on the phone."; exit 1; }
$ADB install -r "$APK" && echo "Installed. Open \"Echo Collector\" on the phone."
