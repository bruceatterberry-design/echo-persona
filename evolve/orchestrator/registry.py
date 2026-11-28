"""Module registry: every cognitive module with its interface, dependencies and OPERATING STATE.

States: active, background, dormant, maintenance, quarantined. Rules (tested):
  * Echo Evolve modules can be moved between active/background/dormant/maintenance by the owner or the orchestrator (always logged).
  * QUARANTINED can be entered only by the supervisor or the recovery path, and left only by the recovery path (PIN). The orchestrator cannot do either.
  * While the supervisor has suspended Echo Evolve (gate.suspended()), every Evolve module REPORTS quarantined whatever its stored state is.
  * Live-core modules (executive, scheduler, ...) are OBSERVED: listed with their dependencies, never controlled from here.
Stored in Echo Evolve's own SQLite (tables created here, so store.py is untouched). Status labels (not_built/foundation/operational) stay in evolve/modules.py."""
from __future__ import annotations

import time

from .. import audit, gate, modules, store

STATES = ("active", "background", "dormant", "maintenance", "quarantined")
FREE_STATES = ("active", "background", "dormant", "maintenance")
QUARANTINE_ENTER = ("supervisor", "recovery")
QUARANTINE_LEAVE = ("recovery",)

# Live-core modules the orchestrator reads but never changes. `file` is where the authority lives.
CORE = {
    "core.executive": {"name": "Executive control (per-message plan)", "file": "core/executive.py", "provides": ["turn plan", "memory-search decision", "note switches"]},
    "core.controller": {"name": "Task-kind rules", "file": "core/controller.py", "provides": ["task kind"]},
    "core.sched": {"name": "Conversation-first scheduler", "file": "core/sched.py", "provides": ["background gating", "memory-pressure suspension"]},
    "core.state": {"name": "Persistent state", "file": "core/state.py", "provides": ["restart-safe focus/offers"]},
    "core.workspace": {"name": "Conversation workspace", "file": "core/workspace.py", "provides": ["per-turn records"]},
    "core.dialogue": {"name": "Dialogue manager (EDIM)", "file": "core/dialogue.py", "provides": ["dialogue state"]},
    "core.goals": {"name": "Goals", "file": "core/goals.py", "provides": ["unfinished intentions"]},
    "core.towerstatus": {"name": "Tower status", "file": "core/towerstatus.py", "provides": ["Tower online/offline"]},
}

# Dependencies of Evolve modules (ids from evolve/modules.py or CORE). Honest about what each really calls.
DEPS = {
    "foundation": [],
    "security": ["foundation"],
    "memory": ["foundation"],
    "graph": ["memory"],
    "metacog": ["foundation", "memory"],
    "dialogue": ["foundation", "memory", "core.dialogue", "core.state"],
    "social": ["foundation", "security"],
    "curiosity": ["memory", "graph", "dream"],
    "dream": ["foundation", "core.towerstatus"],
    "optimizer": ["foundation", "security"],
    "models": ["foundation", "security", "core.towerstatus"],
    "orchestrator": ["foundation", "security", "memory", "core.executive", "core.sched", "core.state", "core.workspace", "core.towerstatus"],
}
# Interfaces each Evolve module offers (names only; the formal contract lives next to the code).
PROVIDES = {
    "foundation": ["config", "audit", "pin", "gate", "store"], "security": ["suspend", "quarantine", "evidence"], "memory": ["working snapshot"],
    "graph": ["claim classes", "provenance", "contradictions"], "metacog": ["conversation measures", "proposals"], "dialogue": ["approvals"],
    "social": ["provider adapters", "budget guard"], "curiosity": ["research queue"], "dream": ["Tower courier"], "optimizer": ["diagnosis", "experiments", "tunables"], "models": ["model records", "discovery", "checksum verification"],
    "orchestrator": ["registry", "health", "tasks (planned)", "resources (planned)"],
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orch_modules (id TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT, by TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS orch_state_log (id INTEGER PRIMARY KEY, t REAL NOT NULL, module TEXT NOT NULL, old TEXT, new TEXT NOT NULL, reason TEXT, by TEXT NOT NULL);
"""


def _conn():
    c = store.conn()
    c.executescript(_SCHEMA)
    return c


def specs() -> dict[str, dict]:
    """All modules, keyed by id: Evolve modules (from the honest inventory) + observed core modules."""
    out: dict[str, dict] = {}
    for m in modules.inventory():
        out[m["id"]] = {"id": m["id"], "name": m["name"], "kind": "evolve", "status": m["status"], "where": m.get("where", "local"),
                        "requires": list(DEPS.get(m["id"], [])), "provides": list(PROVIDES.get(m["id"], []))}
    for mid, c in CORE.items():
        out[mid] = {"id": mid, "name": c["name"], "kind": "core", "status": "live", "where": "local", "file": c["file"], "requires": [], "provides": list(c["provides"])}
    return out


def default_state(spec: dict) -> str:
    if spec["kind"] == "core":
        return "active"
    if spec["status"] == "not_built":
        return "dormant"
    return "active" if spec["id"] in ("foundation", "security") else "background"


def stored_state(module: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM orch_modules WHERE id=?", (module,)).fetchone()
    return dict(r) if r else None


def state_of(module: str) -> dict:
    """{state, stored, reason, effective_reason}: `state` is what the module effectively is right now."""
    sp = specs().get(module)
    if sp is None:
        return {"state": None, "why": "unknown module"}
    r = stored_state(module)
    stored = r["state"] if r else default_state(sp)
    reason = (r or {}).get("reason") or ("default" if not r else "")
    if sp["kind"] == "evolve" and gate.suspended():
        return {"state": "quarantined", "stored": stored, "reason": reason, "why": "supervisor suspended Echo Evolve"}
    return {"state": stored, "stored": stored, "reason": reason, "why": None}


def set_state(module: str, new: str, reason: str, by: str) -> dict:
    """Change a module's operating state. Returns {ok, ...}; refusals say why and are logged to the audit chain."""
    sp = specs().get(module)
    if sp is None:
        return {"ok": False, "why": "unknown module"}
    if new not in STATES:
        return {"ok": False, "why": f"unknown state {new!r}"}
    if sp["kind"] == "core":
        return {"ok": False, "why": "live-core modules are observed here, not controlled"}
    old = state_of(module)["stored"]
    refusal = None
    if new == "quarantined" and by not in QUARANTINE_ENTER:
        refusal = "only the supervisor or recovery can quarantine a module"
    elif old == "quarantined" and by not in QUARANTINE_LEAVE:
        refusal = "a quarantined module can be released only by the recovery path"
    elif gate.suspended() and new != "quarantined" and by not in QUARANTINE_LEAVE:
        refusal = "Echo Evolve is suspended by the supervisor; states are frozen until recovery"
    if refusal:
        audit.log("orchestrator.state_refused", actor=by, module=module, wanted=new, why=refusal)
        return {"ok": False, "why": refusal}
    now = time.time()
    with _conn() as c:
        c.execute("INSERT INTO orch_modules (id, state, reason, by, updated) VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state, reason=excluded.reason, by=excluded.by, updated=excluded.updated",
                  (module, new, reason[:200], by[:40], now))
        c.execute("INSERT INTO orch_state_log (t, module, old, new, reason, by) VALUES (?,?,?,?,?,?)", (now, module, old, new, reason[:200], by[:40]))
    audit.log("orchestrator.state", actor=by, module=module, old=old, new=new, reason=reason[:120])
    return {"ok": True, "module": module, "old": old, "new": new}


def state_log(limit: int = 20) -> list[dict]:
    with _conn() as c:
        return [dict(r) for r in c.execute("SELECT t, module, old, new, reason, by FROM orch_state_log ORDER BY id DESC LIMIT ?", (limit,))]


# ---- dependency map ----
def dependency_map() -> dict[str, list[str]]:
    return {mid: list(sp["requires"]) for mid, sp in specs().items()}


def missing_dependencies() -> dict[str, list[str]]:
    s = specs()
    return {m: [d for d in sp["requires"] if d not in s] for m, sp in s.items() if any(d not in s for d in sp["requires"])}


def cycles() -> list[list[str]]:
    """Dependency cycles (there must be none). Returns each cycle found as a list of ids."""
    g, found, state = dependency_map(), [], {}

    def visit(n: str, path: list[str]) -> None:
        if state.get(n) == 2:
            return
        if state.get(n) == 1:
            found.append(path[path.index(n):] + [n])
            return
        state[n] = 1
        for d in g.get(n, []):
            if d in g:
                visit(d, path + [n])
        state[n] = 2

    for n in g:
        visit(n, [])
    return found


def dependents(module: str) -> list[str]:
    """Everything that (transitively) needs `module`: what is affected if it fails or is quarantined."""
    g, out, todo = dependency_map(), set(), [module]
    while todo:
        cur = todo.pop()
        for m, reqs in g.items():
            if cur in reqs and m not in out:
                out.add(m)
                todo.append(m)
    return sorted(out)


def snapshot() -> dict:
    """Everything the dashboard needs about modules; reads only."""
    from . import health
    rows = []
    for mid, sp in specs().items():
        st = state_of(mid)
        h = health.status_of(mid, st["state"])
        rows.append({**sp, "state": st["state"], "stored_state": st.get("stored"), "state_reason": st.get("why") or st.get("reason"), "health": h["level"], "health_note": h["note"],
                     "last_beat": h["last_t"], "dependents": dependents(mid)})
    by_state: dict[str, int] = {}
    for r in rows:
        by_state[r["state"]] = by_state.get(r["state"], 0) + 1
    return {"modules": rows, "by_state": by_state, "cycles": cycles(), "missing_dependencies": missing_dependencies(), "recent_changes": state_log(8)}
