"""Bounded autonomous optimisation (brief section 3, module 7): Echo Evolve may change ONLY the settings listed here, only inside their limits, one small step at a
time, at most once per cooldown, always logged with the old value so a change can be undone (`revert`). The list is in CODE (not in a config file Echo Evolve could
edit). Everything else - model, weights, prompts, security, authentication, permissions, memory - is out of reach. `autotune()` is the only automatic caller."""
from __future__ import annotations

import json
import time

from . import audit, config, paths, store

REGISTRY = {
    "dream_sync.every_minutes": {"path": ("dream_sync", "every_minutes"), "min": 10, "max": 240, "max_step": 0.5, "cooldown_h": 24, "type": int,
                                 "why": "how often the Mac checks in with the Tower"},
    "research.max_per_day": {"path": ("research", "max_per_day"), "min": 1, "max": 10, "max_step": 0.5, "cooldown_h": 24 * 7, "type": int,
                             "why": "how many research jobs may be sent to the Tower per day"},
}


def _get(name: str):
    d = config.load()
    for k in REGISTRY[name]["path"]:
        d = d[k]
    return d


def _write(name: str, value) -> None:
    try:
        raw = json.loads(paths.CONFIG.read_text())
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    d = raw
    p = REGISTRY[name]["path"]
    for k in p[:-1]:
        d = d.setdefault(k, {})
    d[p[-1]] = value
    paths.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    paths.CONFIG.write_text(json.dumps(raw, indent=2) + "\n")


def apply(name: str, value, reason: str, by: str = "autotune", now: float | None = None) -> dict:
    spec = REGISTRY.get(name)
    if not spec:
        audit.log("tunable.refused", actor=by, name=str(name)[:40], why="not on the list")
        return {"ok": False, "why": "not an approved tunable"}
    now = now or time.time()
    try:
        value = spec["type"](value)
    except (TypeError, ValueError):
        return {"ok": False, "why": "bad value"}
    if not spec["min"] <= value <= spec["max"]:
        return {"ok": False, "why": f"outside the allowed range {spec['min']}-{spec['max']}"}
    old = _get(name)
    if value == old:
        return {"ok": False, "why": "no change"}
    with store.conn() as c:
        last = c.execute("SELECT t FROM tunable_changes WHERE name=? AND reverted IS NULL AND by!='revert' ORDER BY id DESC LIMIT 1", (name,)).fetchone()
    if by == "autotune" and last and now - last["t"] < spec["cooldown_h"] * 3600:
        return {"ok": False, "why": "cooling down"}
    if old and abs(value - old) > max(1, old * spec["max_step"]):
        return {"ok": False, "why": f"step too big (max {int(spec['max_step'] * 100)}% at a time)"}
    with store.conn() as c:
        cid = c.execute("INSERT INTO tunable_changes (t, name, old, new, reason, by) VALUES (?,?,?,?,?,?)", (now, name, json.dumps(old), json.dumps(value), reason[:200], by)).lastrowid
    _write(name, value)
    audit.log("tunable.changed", actor=by, name=name, old=old, new=value, change=cid)
    store.add_history("optimization", f"{name}: {old} -> {value} ({reason[:100]})", source=by)
    return {"ok": True, "change": cid, "old": old, "new": value}


def revert(change_id: int, by: str = "owner") -> dict:
    with store.conn() as c:
        r = c.execute("SELECT * FROM tunable_changes WHERE id=? AND reverted IS NULL", (change_id,)).fetchone()
        if not r or r["name"] not in REGISTRY:
            return {"ok": False, "why": "nothing to revert"}
        c.execute("UPDATE tunable_changes SET reverted=? WHERE id=?", (time.time(), change_id))
    _write(r["name"], json.loads(r["old"]))
    audit.log("tunable.reverted", actor=by, change=change_id, name=r["name"])
    return {"ok": True, "name": r["name"], "restored": json.loads(r["old"])}


def history(limit: int = 20) -> list[dict]:
    with store.conn() as c:
        return [{"id": r["id"], "t": r["t"], "name": r["name"], "old": json.loads(r["old"]), "new": json.loads(r["new"]), "reason": r["reason"], "by": r["by"], "reverted": r["reverted"]}
                for r in c.execute("SELECT * FROM tunable_changes ORDER BY id DESC LIMIT ?", (limit,))]


def autotune(now: float | None = None) -> list[dict]:
    """The one automatic rule: the Tower check-in interval follows what the last syncs showed.
    Tower away on at least 5 of the last 6 syncs -> check less often (x1.5). Work waited longer than 2 intervals while the Tower was online -> check more often (x2/3)."""
    now = now or time.time()
    with store.conn() as c:
        rows = c.execute("SELECT tower, queued, oldest_wait_s FROM syncs ORDER BY id DESC LIMIT 6").fetchall()
    if len(rows) < 6:
        return []
    cur = _get("dream_sync.every_minutes")
    away = sum(1 for r in rows if r["tower"] != "online")
    if away >= 5:
        return [apply("dream_sync.every_minutes", min(240, round(cur * 1.5)), f"the Tower was away on {away} of the last 6 syncs", now=now)]
    waited = [r for r in rows if r["tower"] == "online" and (r["oldest_wait_s"] or 0) > 2 * cur * 60]
    if waited:
        return [apply("dream_sync.every_minutes", max(10, round(cur * 2 / 3)), f"queued work waited more than 2 intervals while the Tower was online ({len(waited)} times)", now=now)]
    return []
