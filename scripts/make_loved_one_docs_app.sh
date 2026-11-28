#!/bin/zsh
# Build "the loved one's AI Documents.app" on the Desktop: a password, then her Google Drive "AI Documents" folder in Chrome.
# No API key and no Google setup: the page is just a link; Google asks for her Google sign-in if needed. Safe to run again.
# the loved one chooses the password the first time she clicks it ("Change password" is in the same box). Only a salted hash is kept.
set -e
ROOT="${0:A:h:h}"; A="$HOME/Desktop/the loved one's AI Documents.app"; T=$(mktemp -d)
PY="/usr/bin/python3 \" & quoted form of \"$ROOT/scripts/loved_one_docs_lock.py\" & \""
cat > "$T/app.applescript" <<APPLE
property lock : "/usr/bin/python3 " & quoted form of "$ROOT/scripts/loved_one_docs_lock.py"

on run1(cmd, pw, new)
	return do shell script "LOVED_ONE_PW=" & quoted form of pw & " LOVED_ONE_NEW=" & quoted form of new & " " & lock & " " & cmd & " 2>&1; true"
end run1

on makePassword(oldPw)
	repeat
		try
			set a to text returned of (display dialog "Choose a password for your AI Documents icon (at least 6 characters)." default answer "" with hidden answer with title "the loved one's AI Documents" with icon note)
			set b to text returned of (display dialog "Type it once more to be sure." default answer "" with hidden answer with title "the loved one's AI Documents" with icon note)
		on error
			return false
		end try
		if a is not b then
			display dialog "Those two didn't match. Please try again." buttons {"OK"} default button "OK" with title "the loved one's AI Documents" with icon caution
		else if run1("set", oldPw, a) is "ok" then
			return true
		else
			display dialog "That password is too short. Please use at least 6 characters." buttons {"OK"} default button "OK" with title "the loved one's AI Documents" with icon caution
		end if
	end repeat
end makePassword

on openFolder()
	-- the loved one's own Chrome window (its own folder, so the owner's Google sign-in is never used): she signs in to HER account once and Chrome remembers it
	set theUrl to run1("login_url", "", "")
	do shell script "mkdir -p " & quoted form of "$ROOT/data/chrome-loved_one" & "; open -na 'Google Chrome' --args --user-data-dir=" & quoted form of "$ROOT/data/chrome-loved_one" & " --no-first-run --no-default-browser-check --new-window " & quoted form of theUrl
end openFolder

on run
	if run1("status", "", "") is "unset" then
		if makePassword("") then openFolder()
		return
	end if
	repeat
		try
			set r to display dialog "Enter your password to open your AI Documents." default answer "" with hidden answer buttons {"Cancel", "Change password", "Open"} default button "Open" with title "the loved one's AI Documents" with icon note
		on error
			return
		end try
		set pw to text returned of r
		set res to run1("check", pw, "")
		if res is "ok" then
			if button returned of r is "Change password" then
				makePassword(pw)
			else
				openFolder()
			end if
			return
		else if res starts with "locked" then
			display dialog "Too many wrong tries. Please wait a minute and try again." buttons {"OK"} default button "OK" with title "the loved one's AI Documents" with icon stop
			return
		else
			display dialog "That password isn't right. Please try again." buttons {"OK"} default button "OK" with title "the loved one's AI Documents" with icon caution
		end if
	end repeat
end run
APPLE
rm -rf "$A"
osacompile -o "$A" "$T/app.applescript"
# icon: a gold folder on dark, like Echo's colours
(cd "$ROOT" && uv run python - "$T/icon.png" <<'PY'
import sys
from PIL import Image, ImageDraw
im = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
d.rounded_rectangle((60, 60, 964, 964), radius=200, fill=(23, 19, 14, 255))
gold, light = (216, 178, 90, 255), (243, 212, 138, 255)
d.rounded_rectangle((200, 330, 520, 450), radius=40, fill=gold)                      # folder tab
d.rounded_rectangle((200, 390, 824, 760), radius=50, fill=light)                     # folder body
d.rounded_rectangle((200, 450, 824, 760), radius=50, fill=gold)
d.rounded_rectangle((420, 520, 604, 700), radius=30, fill=(23, 19, 14, 255))         # a lock body
d.arc((450, 440, 574, 580), start=180, end=360, fill=(23, 19, 14, 255), width=26)    # the lock's loop
im.save(sys.argv[1])
PY
)
mkdir "$T/i.iconset"
for s in 16 32 128 256 512; do
  sips -z $s $s "$T/icon.png" --out "$T/i.iconset/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$T/icon.png" --out "$T/i.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$T/i.iconset" -o "$A/Contents/Resources/applet.icns"
rm -f "$A/Contents/Resources/Assets.car"
/usr/libexec/PlistBuddy -c "Delete :CFBundleIconName" "$A/Contents/Info.plist" 2>/dev/null || true
codesign --force --deep -s - "$A" 2>/dev/null
touch "$A"; /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$A"
rm -rf "$T"; echo "  the loved one's AI Documents is on the Desktop"
