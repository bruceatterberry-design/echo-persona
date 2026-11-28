"""Module health: heartbeats with a level (ok / degraded / failing) and a note; staleness; default probes that never raise and never call a model.

`status_of(module, state)` gives one of: idle (dormant/quarantined/not running by design), unknown (never reported), healthy, degraded, failing, stale
(no report for `stale_s` while it should be running). Degraded = working with less than normal (e.g. Tower offline): never an error.
Probes are injectable for tests. Reporting health cannot change any state: only registry.set_state does that."""
from __future__ import annotations

import time

from .. import store

LEVELS = ("ok", "degraded", "failing")
STALE_S = 900

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orch_health (module TEXT PRIMARY KEY, last_t REAL, last_level TEXT, last_note TEXT, last_ms REAL, avg_ms REAL,
  ok_count INTEGER NOT NULL DEFAULT 0, degraded_count INTEGER NOT NULL DEFAULT 0, fail_count INTEGER NOT NULL DEFAULT 0, last_fail_t REAL, last_fail_note TEXT);
"""


def _conn():
    c = store.conn()
    c.executescript(_SCHEMA)
    return c


def beat(module: str, level: str = "ok", ms: float | None = None, note: str = "") -> None:
    """Record one health report. Counters per level; a running average of the latency; the last failure is kept."""
    if level not in LEVELS:
        raise ValueError(f"unknown level {level!r}")
    now = time.time()
    counter = {"ok": "ok_count", "degraded": "degraded_count", "failing": "fail_count"}[level]
    with _conn() as c:
        c.execute("INSERT OR IGNORE INTO orch_health (module) VALUES (?)", (module,))
        r = c.execute("SELECT avg_ms FROM orch_health WHERE module=?", (module,)).fetchone()
        avg = r["avg_ms"]
        if ms is not None:
            avg = ms if avg is None else round(0.8 * avg + 0.2 * ms, 2)
        c.execute(f"UPDATE orch_health SET last_t=?, last_level=?, last_note=?, last_ms=?, avg_ms=?, {counter}={counter}+1 WHERE module=?", (now, level, note[:200], ms, avg, module))
        if level == "failing":
            c.execute("UPDATE orch_health SET last_fail_t=?, last_fail_note=? WHERE module=?", (now, note[:200], module))


def status_of(module: str, state: str | None, stale_s: int = STALE_S, now: float | None = None) -> dict:
    now = now or time.time()
    with _conn() as c:
        r = c.execute("SELECT * FROM orch_health WHERE module=?", (module,)).fetchone()
    if state in ("dormant", "quarantined"):
        return {"level": "idle", "note": f"{state} by design", "last_t": r["last_t"] if r else None}
    if r is None or r["last_t"] is None:
        return {"level": "unknown", "note": "no health report yet", "last_t": None}
    if now - r["last_t"] > stale_s:
        return {"level": "stale", "note": f"no report for {int(now - r['last_t'])} s", "last_t": r["last_t"]}
    lvl = {"ok": "healthy", "degraded": "degraded", "failing": "failing"}[r["last_level"]]
    return {"level": lvl, "note": r["last_note"] or "", "last_t": r["last_t"]}


def counters(module: str) -> dict:
    with _conn() as c:
        r = c.execute("SELECT * FROM orch_health WHERE module=?", (module,)).fetchone()
    return dict(r) if r else {}


# ---- default probes: read-only, fast, no model call ----
def _p_foundation():
    from .. import audit
    v = audit.verify()
    return ("ok", "audit chain intact") if v["ok"] else ("failing", f"audit chain broken at entry {v['broken_at']}")


def _p_security():
    from .. import supervisor
    s = supervisor.status()
    if not s.get("required"):
        return "degraded", "supervisor not installed as required"
    return ("ok", "supervisor answering") if s.get("alive") else ("failing", "supervisor not answering")


def _p_tower():
    from core import towerstatus
    t = towerstatus.get()
    return ("ok", "Tower online") if t.get("online") else ("degraded", "Tower offline: running on the Mac alone")


PROBES = {"foundation": _p_foundation, "security": _p_security, "core.towerstatus": _p_tower}


def run_probes(probes: dict | None = None) -> dict:
    """Run each probe, record the result as a heartbeat. A probe that raises is a `failing` heartbeat with the exception type, never an exception here."""
    out = {}
    for mod, fn in (probes if probes is not None else PROBES).items():
        t0 = time.time()
        try:
            level, note = fn()
        except Exception as e:  # noqa: BLE001
            level, note = "failing", f"probe error ({type(e).__name__})"
        ms = round((time.time() - t0) * 1000, 2)
        beat(mod, level, ms, note)
        out[mod] = {"level": level, "note": note, "ms": ms}
    return out
