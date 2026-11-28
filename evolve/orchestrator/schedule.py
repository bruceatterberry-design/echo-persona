"""Orchestrator step 2.7: the schedule that finally ticks the task engine (the owner, 2026-11-18: "turn on the orchestrator").

The existing 5-minute LaunchAgent (`python -m evolve timer-tick`, com.echopersona.evolve-sync) calls `run()` after the dream-sync check. Nothing new is installed.

What it does, and nothing more:
  * if the engine switch is OFF (the default; the owner's plugin or `python -m evolve orch engine on|off`), it does nothing at all;
  * if Echo Evolve is closed (suspended / supervisor not answering), it does nothing;
  * otherwise it files the few ROUTINE tasks that are due (only the harmless, no-model ones listed in ROUTINES; each at most once per interval, never twice at the same time),
    then runs one scheduling pass (tasks.tick), which already respects memory pressure, the conversation-first rule, the Tower budget and per-place slots.
  * "reason" tasks (which call models) are NEVER filed from here: they only exist when a person or another module asks for one.
Every filed task and every outcome goes through the engine's own audit trail. A failure here can never stop the dream-sync timer (the caller wraps this in try/except).
"""
from __future__ import annotations

import time

from .. import gate
from . import tasks

# kind -> (interval seconds, title). All four are no-model handlers that change nothing outside Echo Evolve's own tables.
ROUTINES = {
    "health_probe": (30 * 60, "Routine: module health probes"),
    "feedback_review": (24 * 3600, "Routine: self-review of expected vs actual"),
    "procedure_snapshot": (24 * 3600, "Routine: procedure statistics snapshot"),
    "reflect_review": (24 * 3600, "Routine: reflective review"),
    "turn_checks": (24 * 3600, "Routine: conversation turn checks"),
}
ORIGIN = "schedule"


def _last_filed(kind: str) -> float | None:
    with tasks._conn() as c:
        r = c.execute("SELECT MAX(created) FROM orch_tasks WHERE kind=? AND origin=?", (kind, ORIGIN)).fetchone()
    return r[0] if r and r[0] else None


def due(now: float | None = None) -> list[str]:
    """Which routines are due now (never filed, or filed longer ago than their interval)."""
    now = now or time.time()
    out = []
    for kind, (every, _title) in ROUTINES.items():
        last = _last_filed(kind)
        if last is None or now - last >= every - 30:
            out.append(kind)
    return out


def run(now: float | None = None, probes: dict | None = None) -> dict:
    """One scheduled pass. Never raises."""
    try:
        if not tasks.engine_state()["running"]:
            return {"ran": False, "why": "engine paused"}
        if not gate.allowed():
            return {"ran": False, "why": "Echo Evolve is closed"}
        filed = []
        for kind in due(now):
            r = tasks.submit(kind, ROUTINES[kind][1], origin=ORIGIN)
            if r.get("ok") and not r.get("duplicate"):
                filed.append(kind)
        t = tasks.tick(probes=probes)
        return {"ran": True, "filed": filed, "started": len(t.get("started") or []), "deferred": len(t.get("deferred") or []), "why": t.get("why")}
    except Exception as e:  # noqa: BLE001  (the schedule must never break the timer)
        return {"ran": False, "why": "schedule error: " + type(e).__name__}


def active() -> bool:
    """True when the engine is on AND the 5-minute agent that ticks it is installed (what the dashboard calls 'scheduled')."""
    try:
        from .. import timer
        return bool(tasks.engine_state()["running"] and timer.installed())
    except Exception:  # noqa: BLE001
        return False
