"""Bring a second camera into Echo (the owner, 2026-11-19: another Tapo at the back of the house). One command, run by YOU in a terminal so the camera password is typed by you and never shown:

    .venv-watch/bin/python scripts/camera_setup.py back 10.0.0.NN           # asks for the camera account (username + hidden password), checks it, writes its files
    .venv-watch/bin/python scripts/camera_setup.py back 10.0.0.NN --start   # ... and also starts its service

Before this, in the Tapo app: add the camera, then Camera Settings > Advanced Settings > Camera Account (create a username and password), and give it a fixed address in your router.
What it does: (1) checks the video feed (RTSP) and the control channel (ONVIF); (2) reads the camera's saved positions (presets: name, pan, tilt) or, for a camera that does not turn, makes one fixed view;
(3) writes config/watch-<name>.json (owner-only) and config/watch_views-<name>.json; (4) makes data/watch-<name>/; (5) writes ~/Library/LaunchAgents/com.echopersona.watch-<name>.plist. The password is never printed or logged.
The camera's name: 1-12 lowercase letters or digits ("back"). The front camera is not touched.
"""
from __future__ import annotations

import getpass
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.rtsp_input import input_args  # noqa: E402
from echolink import camera_paths  # noqa: E402

PRESETS_BODY = '<GetPresets xmlns="http://www.onvif.org/ver20/ptz/wsdl"><ProfileToken>profile_1</ProfileToken></GetPresets>'


def parse_presets(xml: str) -> list[dict]:
    """ONVIF GetPresets answer -> [{"token", "name", "pan", "tilt"}] (only presets that report a position)."""
    out = []
    for m in re.finditer(r'<(?:\w+:)?Preset [^>]*token="([^"]+)"[^>]*>(.*?)</(?:\w+:)?Preset>', xml, re.S):
        nm = re.search(r"<(?:\w+:)?Name>([^<]*)", m.group(2))
        pt = re.search(r'PanTilt[^>]*x="([-\d.]+)"[^>]*y="([-\d.]+)"', m.group(2))
        if pt:
            out.append({"token": m.group(1), "name": (nm.group(1).strip() if nm and nm.group(1).strip() else f"position {m.group(1)}"), "pan": float(pt.group(1)), "tilt": float(pt.group(2))})
    return out


def views_json(presets: list[dict], cam: str) -> dict:
    """The camera's views file. With saved positions: one view each. Without (a camera that does not turn, or none saved yet): ONE fixed view named after the camera, no preset token."""
    if not presets:
        return {"views": {cam: {"label": cam.capitalize(), "pan": 0.0, "tilt": 0.0}}, "rest_view": cam, "_note": "fixed view: no saved positions were found (a fixed camera, or none saved in the Tapo app yet)"}
    views = {}
    for p in presets:
        key = re.sub(r"\s+", " ", p["name"].lower())[:30]
        views[key] = {"label": p["name"][:30], "pan": p["pan"], "tilt": p["tilt"], "preset_token": p["token"]}
    return {"views": views, "rest_view": next(iter(views))}


def mask(text: str, secrets: list[str]) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "***").replace(urllib.parse.quote(s, safe=""), "***")
    return text


def plist_text(cam: str) -> str:
    camera_paths.clean(cam)
    r = str(ROOT)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.echopersona.watch-{cam}</string>
  <key>ProgramArguments</key><array><string>/opt/homebrew/bin/uv</string><string>run</string><string>--no-project</string><string>--python</string><string>{r}/.venv-watch/bin/python</string><string>python</string><string>{r}/scripts/watch_service.py</string></array>
  <key>WorkingDirectory</key><string>{r}</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string><key>PYTHONUNBUFFERED</key><string>1</string><key>WATCH_CAM</key><string>{cam}</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>{r}/logs/com.echopersona.watch-{cam}.log</string>
  <key>StandardErrorPath</key><string>{r}/logs/com.echopersona.watch-{cam}.log</string>
</dict></plist>
"""


def check_video(ip: str, port: int, user: str, pw: str) -> tuple[bool, str]:
    url = f"rtsp://{urllib.parse.quote(user, safe='')}:{urllib.parse.quote(pw, safe='')}@{ip}:{port}/stream1"
    r = subprocess.run(["ffmpeg", "-loglevel", "error", *input_args(url), "-frames:v", "1", "-f", "null", "-"], capture_output=True, text=True, timeout=40)
    return r.returncode == 0, mask(r.stderr.strip()[-200:], [user, pw])


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    cam, ip = camera_paths.clean(argv[0]), argv[1]
    if not cam:
        print("The front camera is already set up. Choose a name like 'back'.")
        return 2
    if not re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", ip):
        print("Give the camera's address as numbers, like 10.0.0.2.")
        return 2
    cfg_path, views_path = ROOT / "config" / f"watch-{cam}.json", ROOT / "config" / f"watch_views-{cam}.json"
    if cfg_path.exists() and "--force" not in argv:
        print(f"{cfg_path.name} already exists. Use --force to replace it.")
        return 2
    user = input("Camera account username (from the Tapo app): ").strip()
    pw = getpass.getpass("Camera account password (hidden): ")
    c = {"ip": ip, "username": user, "password": pw, "rtsp_port": 554, "onvif_port": 2020}
    print("1. Video feed ...", end=" ", flush=True)
    ok, why = check_video(ip, 554, user, pw)
    print("OK" if ok else f"FAILED ({why or 'no answer'}). Check: the camera account, that the address is right, and that the camera is on Wi-Fi.")
    if not ok:
        return 1
    os.environ["WATCH_CAM"] = cam                                                           # the camera service's own classes, pointed at THIS camera
    cfg_path.write_text(json.dumps({"camera": c, "sos": {"room_voice": False, "custom_audio_id": None}}, indent=1))
    cfg_path.chmod(0o600)
    views_path.write_text(json.dumps({"views": {}}))
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import watch_service as ws
        presets = parse_presets(ws.Camera()._call(PRESETS_BODY))
        print(f"2. Control channel ... OK, {len(presets)} saved position(s)" + ("" if presets else " (so it will be treated as a FIXED view; save positions in the Tapo app if it turns)"))
    except Exception as e:  # noqa: BLE001
        presets = []
        print(f"2. Control channel ... no answer ({type(e).__name__}); treating it as a fixed camera")
    views_path.write_text(json.dumps(views_json(presets, cam), indent=1))
    for sub in ("snaps", "alerts", "refs", "snapshots"):
        (ROOT / "data" / f"watch-{cam}" / sub).mkdir(parents=True, exist_ok=True)
    model_dir = ROOT / "data" / f"watch-{cam}" / "models"
    if not model_dir.exists():
        model_dir.symlink_to(ROOT / "data" / "watch" / "models")                                # the same detector weights as the front camera
    plist = Path.home() / "Library" / "LaunchAgents" / f"com.echopersona.watch-{cam}.plist"
    plist.write_text(plist_text(cam))
    print(f"3. Wrote config/{cfg_path.name} (owner-only), config/{views_path.name}, data/watch-{cam}/, and {plist.name}")
    if "--start" in argv:
        r = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)], capture_output=True, text=True)
        print("4. Service started." if r.returncode == 0 else f"4. Could not start it: {r.stderr.strip()[:120]}")
    else:
        print(f"4. To start it: launchctl bootstrap gui/$(id -u) {plist}")
    print("Done. Nothing about the password was printed or logged.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
