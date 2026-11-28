"""The dream-sync timer (the owner, 2026-11-13: "run dream-sync on a timer"). A macOS LaunchAgent (scripts/install_evolve_sync.sh) starts `python -m evolve timer-tick`
every 5 minutes; THIS decides whether a sync is actually due, from config `dream_sync` {enabled, every_minutes}, so changing the interval from the plugin needs no
re-install. It is a separate small process (not inside Echo's core), does nothing when Echo Evolve is off/suspended, and does not even ask the Tower while the
queue is empty. Status is stored for the dashboard."""
from __future__ import annotations

import json
import subprocess
import time

from . import config, curiosity, dream, gate, store

MIN_EVERY, MAX_EVERY = 5, 1440
LABEL = "com.echopersona.evolve-sync"


def _set(key: str, v: dict) -> None:
    with store.conn() as c:
        c.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(v)))


def _get(key: str) -> dict | None:
    try:
        with store.conn() as c:
            r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else None
    except Exception:  # noqa: BLE001
        return None


def settings() -> dict:
    d = config.load()["dream_sync"]
    return {"enabled": bool(d["enabled"]), "every_minutes": max(MIN_EVERY, min(MAX_EVERY, int(d["every_minutes"])))}


def tick_if_due(now: float | None = None, post=None) -> dict:
    now = now or time.time()
    s = settings()
    last = _get("timer") or {}
    if not s["enabled"]:
        return {"ran": False, "why": "timer is off"}
    if not gate.allowed():
        _set("timer", {"at": round(now), "outcome": "skipped: Echo Evolve is off or suspended", "ran": False})
        return {"ran": False, "why": "Echo Evolve is off or suspended"}
    if last.get("ran_at") and now - last["ran_at"] < s["every_minutes"] * 60 - 30:
        return {"ran": False, "why": "not due yet"}
    if not curiosity.summary()["counts"].get("queued") and not curiosity.summary()["counts"].get("submitted"):
        _set("timer", {"at": round(now), "ran_at": last.get("ran_at"), "outcome": "nothing queued (Tower not contacted)", "ran": False})        # an empty check does not use up the interval
        return {"ran": False, "why": "nothing queued"}
    rep = dream.sync(post)
    out = rep.get("why") or rep.get("skipped") or (f"dispatched {rep['dispatched']}" if rep.get("dispatched") else "ok")
    _set("timer", {"at": round(now), "ran_at": round(now), "outcome": f"{rep.get('tower')}: {out}"[:200], "ran": True})
    try:
        from . import tunables
        tunables.autotune(now)                    # bounded, logged, reversible (evolve/tunables.py)
    except Exception:  # noqa: BLE001
        pass
    return {"ran": True, "report": rep}


_inst: dict = {"at": 0.0, "v": None}


def installed() -> bool | None:
    if time.time() - _inst["at"] < 30:
        return _inst["v"]
    v = _installed_now()
    _inst.update(at=time.time(), v=v)
    return v


def _installed_now() -> bool | None:
    try:
        import os
        r = subprocess.run(["/bin/launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], capture_output=True, text=True, timeout=2)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return None


def info(now: float | None = None) -> dict:
    now = now or time.time()
    s, last = settings(), _get("timer") or {}
    nxt = (last["ran_at"] + s["every_minutes"] * 60) if last.get("ran_at") else None
    return s | {"agent_installed": installed(), "last": {k: last.get(k) for k in ("at", "outcome", "ran")} if last else None, "next_due": round(nxt) if nxt and s["enabled"] else None}
