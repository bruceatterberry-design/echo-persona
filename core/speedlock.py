"""Speed lock (the owner 2026-11-25): "keep everything we fixed as the default and no matter what the circumstance, don't let any process change this behavior. I want fast, fast, fast."

What is locked, and how:
  * three behaviours are hard-wired ON in the code (evolution_switch() cannot be told otherwise by a config file, an environment variable or a plugin):
    stable_tools (the same tool list every reply, so the prompt prefix never changes), quiet_batch (fact reading waits for quiet time), turn_warm (after every reply the
    conversation is read, ready for the next message). The conversation re-read after a plugin change/restart (core/warmkeep.py keep_warm) has no switch at all.
  * check(): compares the live system with config/speed_lock.json (the model server's LaunchAgent settings, keep_alive, the scheduler) and PUTS BACK the two config switches if
    anything flipped them; every other drift is reported loudly, never silently accepted.
  * the one way out is the environment variable ECHO_SPEED_LOCK_OFF=1 in the LaunchAgent (a person editing that file on purpose); it is logged as a warning every time.
Rules only: no model call, no network.
"""
from __future__ import annotations

import json
import logging
import os
import plistlib
import re
import time
from pathlib import Path

log = logging.getLogger("echo")
ROOT = Path(__file__).resolve().parents[1]
LOCKED_SWITCHES = frozenset({"stable_tools", "quiet_batch", "turn_warm"})
EMERGENCY_ENV = "ECHO_SPEED_LOCK_OFF"
BASELINE = ROOT / "config" / "speed_lock.json"
OLLAMA_PLIST = Path.home() / "Library" / "LaunchAgents" / "com.echopersona.ollama.plist"


def emergency_off() -> bool:
    return os.environ.get(EMERGENCY_ENV) == "1"


def locked(name: str) -> bool:
    """Is this behaviour hard-wired on? (Always, unless a person set the emergency variable in the LaunchAgent.)"""
    if name not in LOCKED_SWITCHES:
        return False
    if emergency_off():
        log.warning("SPEED LOCK IS OFF (%s=1): %s is not being held on", EMERGENCY_ENV, name)
        return False
    return True


def _baseline(path: Path = BASELINE) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def repair_evolution(root: Path = ROOT, base: dict | None = None) -> list[str]:
    """Put config/evolution.json's speed switches back to what the baseline says (atomic write). Returns what was repaired."""
    base = base if base is not None else _baseline(root / "config" / "speed_lock.json")
    want = base.get("evolution") or {}
    p = root / "config" / "evolution.json"
    try:
        cur = json.loads(p.read_text())
    except (OSError, ValueError):
        return []
    fixed = [k for k, v in want.items() if cur.get(k) is not v]
    if fixed:
        cur.update({k: want[k] for k in fixed})
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, indent=1))
        tmp.replace(p)
        log.warning("speed lock: put back %s in config/evolution.json", ", ".join(fixed))
    return fixed


def check(root: Path = ROOT, plist: Path = OLLAMA_PLIST, repair: bool = True) -> dict:
    """The live system against the baseline. {"ok", "problems": [...], "repaired": [...], "checked_at"}. Never raises."""
    problems: list[str] = []
    repaired: list[str] = []
    try:
        base = _baseline(root / "config" / "speed_lock.json")
        if not base:
            return {"ok": False, "problems": ["config/speed_lock.json is missing: the speed baseline is not there"], "repaired": [], "checked_at": time.time()}
        if emergency_off():
            problems.append(f"{EMERGENCY_ENV}=1: the speed lock has been switched off on purpose")
        if repair:
            repaired = repair_evolution(root, base)
        else:
            try:
                cur = json.loads((root / "config" / "evolution.json").read_text())
                problems += [f"config/evolution.json {k} is {cur.get(k)!r}, expected {v!r}" for k, v in (base.get("evolution") or {}).items() if cur.get(k) is not v]
            except (OSError, ValueError):
                pass
        want_y = base.get("echo_yaml") or {}
        try:
            y = (root / "config" / "echo.yaml").read_text()
            for k, v in want_y.items():
                m = re.search(r"^\s*" + re.escape(k) + r":\s*[\"']?([^\"'\s#]+)", y, re.M)
                if not m or m.group(1) != str(v):
                    problems.append(f"config/echo.yaml {k} is {m.group(1) if m else 'missing'}, expected {v}")
        except OSError:
            problems.append("config/echo.yaml could not be read")
        try:
            env = plistlib.load(plist.open("rb")).get("EnvironmentVariables", {})
            for k, v in (base.get("ollama_env") or {}).items():
                if str(env.get(k)) != str(v):
                    problems.append(f"the model server (LaunchAgent) {k} is {env.get(k)!r}, expected {v!r}")
        except (OSError, ValueError, plistlib.InvalidFileException):
            problems.append("the model server's LaunchAgent settings could not be read")
        sched = base.get("scheduler") or {}
        try:
            s = json.loads((root / "config" / "scheduler.json").read_text())
        except (OSError, ValueError):
            s = {}                                           # no file = the built-in defaults (background on, 20 s quiet), which is what we want
        if sched.get("background") and s.get("background") is False:
            problems.append("config/scheduler.json has background work switched off: the conversation can no longer be read ahead")
        if s.get("quiet_seconds") is not None and s["quiet_seconds"] > sched.get("max_quiet_seconds", 20):
            problems.append(f"config/scheduler.json quiet_seconds is {s['quiet_seconds']}, more than {sched.get('max_quiet_seconds', 20)}")
    except Exception as e:  # noqa: BLE001  (a broken check must never hurt a conversation)
        problems.append(f"the speed check itself failed: {type(e).__name__}")
    for p in problems:
        log.warning("speed lock: %s", p)
    return {"ok": not problems, "problems": problems, "repaired": repaired, "checked_at": time.time()}
