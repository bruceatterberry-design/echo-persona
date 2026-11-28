"""Restart an Echo service that is running but FROZEN (the owner, 2026-11-18: "make sure the services come back as soon as possible").

launchd restarts a service that EXITS. It cannot tell when one is alive but stuck (on 2026-11-18 a stalled video stream froze the camera service's main loop for four hours). This check runs every
minute (LaunchAgent com.echopersona.watchdog) over five services and restarts one with `launchctl kickstart -k` when it is clearly frozen:

  watch     camera service   data/watch/heartbeat.json     stale after 5 min
  sweep     night sweep      data/watch/hb-sweep.json      stale after 7 min (a vision-model look can take two)
  identity  recognition      data/watch/hb-identity.json   stale after 10 min (loading its models takes a while)
  core      Echo's brain     GET http://127.0.0.1:8765/health   3 failed checks in a row (3 minutes)
  echolink  tablet gateway   GET https://127.0.0.1:8771/v1/hello 3 failed checks in a row

Guards: never within a grace period of a start, never more than once per cooldown per service, and nothing for a service that is not running at all (launchd's own restart handles that).
Standard library only.   python3 scripts/watch_watchdog.py [--verbose] [--only watch] [--stale 20]  (--stale is a test switch for heartbeat services)
"""
from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WATCH = ROOT / "data" / "watch"
STATE = WATCH / "watchdog.json"
SERVICES = {
    "watch": {"label": "com.echopersona.watch", "hb": "heartbeat.json", "stale": 300, "grace": 150, "cooldown": 600},
    "watch-back": {"label": "com.echopersona.watch-back", "hb": "../watch-back/heartbeat.json", "stale": 300, "grace": 150, "cooldown": 600},      # the back camera's service, once it exists
    "sweep": {"label": "com.echopersona.sweep", "hb": "hb-sweep.json", "stale": 420, "grace": 150, "cooldown": 600},
    "watch-patio": {"label": "com.echopersona.watch-patio", "hb": "../watch-patio/heartbeat.json", "stale": 300, "grace": 150, "cooldown": 600},      # the patio camera's service
    "sweep-patio": {"label": "com.echopersona.sweep-patio", "hb": "hb-sweep-patio.json", "stale": 420, "grace": 150, "cooldown": 600},
    "identity": {"label": "com.echopersona.identity", "hb": "hb-identity.json", "stale": 600, "grace": 240, "cooldown": 900},
    "core": {"label": "com.echopersona.core", "probe": "http://127.0.0.1:8765/health", "fails": 3, "grace": 240, "cooldown": 900},
    "echolink": {"label": "com.echopersona.echolink", "probe": "https://127.0.0.1:8771/v1/hello", "fails": 3, "grace": 180, "cooldown": 900},
}


def decide(hb: dict | None, pid_age_s: float | None, now: float, last_restart: float, stale_s: float = 300, grace_s: float = 150, cooldown_s: float = 600) -> tuple[bool, str]:
    """Heartbeat services. pid_age_s = how long the process has been running (None = not running)."""
    if pid_age_s is None:
        return False, "not running (launchd restarts it)"
    if now - last_restart < cooldown_s:
        return False, "restarted recently"
    if pid_age_s < grace_s:
        return False, "just started"
    if not hb or "ts" not in hb:
        return True, f"running for {int(pid_age_s)} s and never wrote a heartbeat"
    age = now - float(hb["ts"])
    return (True, f"heartbeat is {int(age)} s old") if age > stale_s else (False, "alive")


def decide_probe(ok: bool, fails_before: int, pid_age_s: float | None, now: float, last_restart: float, need: int = 3, grace_s: float = 240, cooldown_s: float = 900) -> tuple[bool, str, int]:
    """Health-check services. Returns (restart?, why, new consecutive-failure count). A pass resets the count; a restart needs `need` failures in a row."""
    if pid_age_s is None:
        return False, "not running (launchd restarts it)", 0
    if ok:
        return False, "alive", 0
    if pid_age_s < grace_s:
        return False, "just started", 0
    fails = fails_before + 1
    if fails < need:
        return False, f"no answer ({fails}/{need})", fails
    if now - last_restart < cooldown_s:
        return False, "restarted recently", fails
    return True, f"no answer {fails} checks in a row", 0


def launchd_pid(label: str) -> int | None:
    r = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        if line.strip().startswith("pid ="):
            try:
                return int(line.split("=")[1])
            except ValueError:
                return None
    return None


def age_of(pid: int) -> float | None:
    r = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    if not r:
        return None
    days, rest = r.split("-", 1) if "-" in r else ("0", r)
    parts = [int(x) for x in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return int(days) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def probe_ok(url: str) -> bool:
    try:
        ctx = ssl._create_unverified_context() if url.startswith("https") else None          # loopback only: Echo's own certificate
        with urllib.request.urlopen(url, timeout=5, context=ctx) as r:
            return 200 <= r.status < 300
    except Exception:  # noqa: BLE001
        return False


def _load() -> dict:
    try:
        d = json.loads(STATE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def main() -> int:
    argv = sys.argv
    only = argv[argv.index("--only") + 1] if "--only" in argv else None
    stale_override = float(argv[argv.index("--stale") + 1]) if "--stale" in argv else None
    now = time.time()
    st = _load()
    st = {k: v for k, v in st.items() if isinstance(v, dict) and k in SERVICES} if "watch" in st or "sweep" in st or "core" in st else {}      # the old one-service format is dropped
    for name, cfg in SERVICES.items():
        if only and name != only:
            continue
        pid = launchd_pid(cfg["label"])
        age = age_of(pid) if pid else None
        mine = st.setdefault(name, {})
        last = float(mine.get("last_restart", 0))
        if "hb" in cfg:
            try:
                hb = json.loads((WATCH / cfg["hb"]).read_text())
            except (OSError, ValueError):
                hb = None
            go, why = decide(hb, age, now, last, stale_override or cfg["stale"], cfg["grace"], cfg["cooldown"])
        else:
            go, why, mine["fails"] = decide_probe(probe_ok(cfg["probe"]) if age is not None else True, int(mine.get("fails", 0)), age, now, last, cfg["fails"], cfg["grace"], cfg["cooldown"])
        if go:
            print(time.strftime("%H:%M:%S"), f"{name} restart:", why, flush=True)
            subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{cfg['label']}"], capture_output=True)
            mine.update(last_restart=now, why=why, fails=0)
        elif "--verbose" in argv:
            print(time.strftime("%H:%M:%S"), f"{name} ok:", why)
    STATE.write_text(json.dumps(st))
    return 0


if __name__ == "__main__":
    sys.exit(main())
