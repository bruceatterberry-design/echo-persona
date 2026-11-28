"""Echo's health watcher: every minute looks at Echo's services, the tower, severe weather and the backups, and texts OWNER (only) when
echolink/health_alerts.py says it is real trouble. Texts go through echolink/notify.py (his number, the on/off list, the daily cap).

Run by LaunchAgent com.echopersona.alertwatch with Echo's own Python:   .venv/bin/python scripts/alert_watch.py
Try it without texting:                                             .venv/bin/python scripts/alert_watch.py --dry
Read-only except for the text itself and its own state file (data/alerts/health-state.json).
"""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import alerts as weather, status, towerstatus  # noqa: E402
from echolink import health_alerts, notify  # noqa: E402

STATE = ROOT / "data" / "alerts" / "health-state.json"
EXTRA = {"com.echopersona.echolink": "Tablet link", "com.echopersona.watch": "Camera service", "com.echopersona.core": "Echo's core"}
STEP, WEATHER_EVERY, BACKUP_EVERY = 60, 300, 1800


def say(*a) -> None:
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def pids() -> dict[str, bool]:
    out = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=10).stdout
    d = {}
    for line in out.splitlines():
        p = line.split("\t")
        if len(p) == 3:
            d[p[2]] = p[0] != "-"
    return d


def core_answers() -> bool:
    try:
        urllib.request.urlopen("http://127.0.0.1:8765/api/goals", timeout=4).read(50)
        return True
    except Exception:  # noqa: BLE001
        return False


def services_obs() -> dict[str, bool]:
    running = pids()
    ok = {}
    for s in status.services():
        if s["label"] != "com.echopersona.core":
            ok[s["name"]] = bool(s["ok"])
    for label, name in EXTRA.items():
        ok[name] = running.get(label, False) and (core_answers() if label == "com.echopersona.core" else True)
    return ok


def tower_obs() -> bool | None:
    t = towerstatus.get()
    if t.get("online"):
        return True
    return False if t.get("reason_code") == "offline" else None        # the bridge itself not answering is not "the tower is off"


def time_machine_days() -> float | None:
    try:
        raw = subprocess.run(["defaults", "export", "/Library/Preferences/com.apple.TimeMachine", "-"], capture_output=True, timeout=15).stdout
        newest = None
        for d in plistlib.loads(raw).get("Destinations", []):
            for t in d.get("SnapshotDates", []):
                t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
                newest = t if newest is None or t > newest else newest
        return None if newest is None else round((datetime.now(timezone.utc) - newest).total_seconds() / 86400, 2)
    except Exception:  # noqa: BLE001
        return None


def backups_obs() -> dict:
    b = status.backups(ROOT, Path("/Volumes/External storage/EchoPersona-Data"))
    return {"mismatched": b["dataset_copy"].get("mismatched"), "drill_ok": b["restore_drill"].get("ok"),
            "memory_days": b["memory_snapshot"].get("days"), "tm_days": time_machine_days()}


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    tmp.replace(STATE)


def safe(fn):
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        say("check failed:", fn.__name__, type(e).__name__)
        return None


def main(dry: bool) -> None:
    state, last_w, last_b = load_state(), 0.0, 0.0
    say("health watcher started" + (" (dry run: no texts)" if dry else ""))
    while True:
        now = time.time()
        obs: dict = {"services": safe(services_obs), "tower_online": safe(tower_obs)}
        if now - last_w >= WEATHER_EVERY:
            obs["weather"], last_w = safe(weather.active), now
        if now - last_b >= BACKUP_EVERY:
            obs["backups"], last_b = safe(backups_obs), now
        msgs, new_state = health_alerts.decide(obs, state, now)
        if dry:
            say("readings:", json.dumps(obs, default=str)[:700])
            say("would text:", msgs or "nothing")
            return
        keep = True
        for kind, text in msgs:
            result = notify.send(kind, text)
            say("text:", kind, "->", result)
            if result in ("limit", "duplicate") or result.startswith("failed"):
                keep = False                                           # try again next minute; do not mark it as told
        if keep:
            state = new_state
            save_state(state)
        time.sleep(STEP)


if __name__ == "__main__":
    main("--dry" in sys.argv)
