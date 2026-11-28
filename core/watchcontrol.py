"""Camera controls for the Home plugin's OWN screens: point the carport camera at one of its saved views, nudge it, or hand it back to the schedule.

How it stays safe (the owner, 2026-11-16: "controls to move the camera and select a view inside the plugin"):
  * Only a plugin SCREEN can ask (core/plugins.py call_tool, before any plugin code runs); Echo's own chat never reaches that hook,
    so Echo cannot move the camera by himself. The camera's login never leaves the camera service (scripts/watch_service.py).
  * The core only checks the request and writes ONE small command file (data/watch/command.json); the camera service checks it
    again, does it, and gives the camera back to its schedule when the hold runs out.
  * Only saved views (config/watch_views.json), small nudges (-1/0/+1 steps), hold-to-turn ("move" then "stop"), holds of 5-120 minutes, "release", or
    deleting one Cat Roll picture. Nothing else.
Standard library only: the camera service imports this same module.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
def _sfx(cam: str) -> str:
    """"" for the front camera, "-back" for a camera named back (same naming as echolink/camera_paths.py; a bad name raises, it never falls back to the front camera)."""
    cam = (cam or "").strip().lower()
    if cam and not re.fullmatch(r"[a-z0-9]{1,12}", cam):
        raise ValueError("not a camera name")
    return f"-{cam}" if cam else ""


SAFE = re.compile(r"^[A-Za-z0-9._-]{1,120}\.jpg$")
LIGHT_MINUTES = (1, 5, 10, 30)       # the white light switches itself off after this long (never left on by accident)
DEFAULT_LIGHT_MINUTES = 10
MINUTES = (5, 15, 60, 120)            # how long the camera stays where you put it before going back to its schedule
DEFAULT_MINUTES = 15
STEP = 0.08                           # one nudge = 8% of the camera's range (about a hand-width of picture)


def views(root: Path = ROOT, cam: str = "") -> dict:
    try:
        d = json.loads((root / "config" / f"watch_views{_sfx(cam)}.json").read_text())
        return {k: v for k, v in (d.get("views") or {}).items() if isinstance(v, dict) and v.get("preset_token")}
    except (OSError, ValueError):
        return {}


def _minutes(v) -> int:
    try:
        m = int(v)
    except (TypeError, ValueError):
        return DEFAULT_MINUTES
    return m if m in MINUTES else min(MINUTES, key=lambda x: abs(x - m))


def _step(v) -> int | None:
    """A whole number, or None. 0.5, 'a', True and None are not steps."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v == int(v) else None
    if isinstance(v, str) and v.strip().lstrip("-").isdigit():
        return int(v)
    return None


def validate(cmd: object, known: dict) -> dict | None:
    """The command cleaned, or None if it is not one of the few allowed things. Used by the core AND by the camera service."""
    if not isinstance(cmd, dict):
        return None
    do = cmd.get("do")
    if do == "goto":
        name = str(cmd.get("name", "")).lower().strip()
        return {"do": "goto", "name": name, "minutes": _minutes(cmd.get("minutes"))} if name in known else None
    if do == "nudge":
        dx, dy = _step(cmd.get("dx", 0)), _step(cmd.get("dy", 0))
        if dx not in (-1, 0, 1) or dy not in (-1, 0, 1) or (dx == 0 and dy == 0):
            return None
        return {"do": "nudge", "dx": dx, "dy": dy, "minutes": _minutes(cmd.get("minutes"))}
    if do == "move":                                # hold-to-turn: the app repeats this every ~0.6 s while a finger is down; the camera service stops by itself soon after the last one
        dx, dy = _step(cmd.get("dx", 0)), _step(cmd.get("dy", 0))
        if dx not in (-1, 0, 1) or dy not in (-1, 0, 1) or (dx == 0 and dy == 0):
            return None
        return {"do": "move", "dx": dx, "dy": dy, "minutes": _minutes(cmd.get("minutes"))}
    if do == "stop":
        return {"do": "stop", "minutes": _minutes(cmd.get("minutes"))}
    if do == "release":
        return {"do": "release"}
    if do == "light":                               # the camera's white lamp (full-colour night light): on for a while, or off
        on = cmd.get("on")
        if not isinstance(on, bool):
            return None
        try:
            m = int(cmd.get("minutes"))
        except (TypeError, ValueError):
            m = DEFAULT_LIGHT_MINUTES
        return {"do": "light", "on": on, "minutes": min(LIGHT_MINUTES, key=lambda x: abs(x - m))}
    if do == "snapshot":
        return {"do": "snapshot"}
    if do in ("sos", "sos_stop"):                   # SOS: the camera's white light flashes for about a minute and the owner is texted (the app asks "are you sure?" first). No siren: this camera won't sound it from here.
        return {"do": do}
    if do == "label":                               # the owner's answer on a "Who?" card (core/identity.py): a name, "stranger" or "skip"; never touches the camera
        try:
            sid = int(cmd.get("subject"))
        except (TypeError, ValueError):
            return None
        name = " ".join(str(cmd.get("name", "")).split())
        return {"do": "label", "subject": sid, "name": name} if sid > 0 and 1 <= len(name) <= 40 else None
    if do == "clear_who":                           # the Who? screen's "Clear all": every picture still waiting for a name (core/identity.py clear_waiting)
        return {"do": "clear_who"}
    if do == "delete":                              # a Cat Roll picture, by plain file name; the live frame can't be deleted
        name = str(cmd.get("name", ""))
        return {"do": "delete", "name": name} if SAFE.match(name) and name != "live.jpg" else None
    return None


def _delete(name: str, root: Path, now: float, cam: str = "") -> dict:
    """Really remove one Cat Roll picture (and its drawn-boxes copy, if any). Only from data/watch/snaps; logged in data/watch/deleted.jsonl."""
    snaps = root / "data" / f"watch{_sfx(cam)}" / "snaps"
    p = snaps / name
    if not p.is_file():
        return {"ok": False, "why": "That picture is already gone."}
    p.unlink()
    (snaps / name.replace(".jpg", "_boxed.jpg")).unlink(missing_ok=True)
    with (root / "data" / f"watch{_sfx(cam)}" / "deleted.jsonl").open("a") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)), "name": name, "by": "Home screen"}) + "\n")
    return {"ok": True, "say": "Deleted."}


def apply(args: dict, root: Path = ROOT, now: float | None = None, cam: str = "") -> dict:
    """What a screen's button does. Returns {"ok": bool, "say": str} for the screen; never raises."""
    try:
        now = now or time.time()
        known = views(root, cam)
        cmd = validate(args, known)
        if cmd is None:
            return {"ok": False, "why": "That isn't something the camera can do from here."}
        if cmd["do"] == "delete":
            return _delete(cmd["name"], root, now, cam)
        if cmd["do"] == "label":
            from core import identity
            return identity.label(cmd["subject"], cmd["name"], root, now)
        if cmd["do"] == "clear_who":
            from core import identity
            return identity.clear_waiting(root)
        p = root / "data" / f"watch{_sfx(cam)}" / "command.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = {**cmd, "id": f"{now:.3f}", "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))}
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".cmd-")
        with os.fdopen(fd, "w") as f:
            json.dump(rec, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)                         # the camera service never sees a half-written file
        if cmd["do"] == "goto":
            say = f"Pointing the camera at {known[cmd['name']].get('label', cmd['name'])} for {cmd['minutes']} minutes."
        elif cmd["do"] == "light":
            say = f"The white light is on for up to {cmd['minutes']} minutes." if cmd["on"] else "The white light is off."
        elif cmd["do"] == "snapshot":
            say = "Taking a picture."
        elif cmd["do"] == "sos":
            say = "SOS is on: the camera's white light is flashing and the owner has been texted."
        elif cmd["do"] == "sos_stop":
            say = "SOS stopped."
        elif cmd["do"] in ("nudge", "move", "stop"):
            say = "Moving the camera a little. It will stay there for " + str(cmd["minutes"]) + " minutes."
        else:
            say = "The camera is going back to its normal schedule."
        return {"ok": True, "say": say, "id": rec["id"]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "why": "That didn't work (" + type(e).__name__ + ")."}


def snapshot(root: Path = ROOT, wait: float = 12.0, cam: str = "") -> dict:
    """Ask the camera service for a full-quality still (it grabs 1080p) and wait for it. Returns {"ok": True, "path": Path, "name": str} or {"ok": False, "why": str}."""
    try:
        now = time.time()
        cid = f"{now:.3f}"
        d = root / "data" / f"watch{_sfx(cam)}"
        d.mkdir(parents=True, exist_ok=True)
        done = d / "snapshot_done.json"
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".cmd-")
        with os.fdopen(fd, "w") as f:
            json.dump({"do": "snapshot", "id": cid, "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))}, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, d / "command.json")
        end = now + wait
        while time.time() < end:
            try:
                r = json.loads(done.read_text())
                if r.get("id") == cid:
                    p = d / "snapshots" / str(r.get("name", ""))
                    if r.get("ok") and re.fullmatch(r"[A-Za-z0-9._-]{1,80}\.jpg", p.name) and p.is_file():
                        return {"ok": True, "path": p, "name": p.name}
                    return {"ok": False, "why": "The camera couldn't take the picture."}
            except (OSError, ValueError):
                pass
            time.sleep(0.15)
        return {"ok": False, "why": "The camera took too long to answer."}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "why": "That didn't work (" + type(e).__name__ + ")."}
