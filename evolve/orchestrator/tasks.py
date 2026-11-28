"""Task engine for the Cognitive Orchestrator (step 2.3): intake -> classify -> priority -> decompose -> plan -> execute -> track -> evaluate.

Echo Evolve's own work (research, diagnoses, experiments, probes) becomes tasks with a shared life cycle. The engine is PAUSED BY DEFAULT and is not scheduled by anything yet.
It never touches the reply path and never starts work the resource budget refuses (conversation first, memory pressure, closed gate, Tower VRAM).

Guarantees (tested):
  * restart-safe: tasks live in Echo Evolve's SQLite; a task whose process died (or whose lease ran out) is `interrupted` and re-queued, up to max_attempts, else failed.
  * yields: a local-model task that sees the conversation start raises Yield, goes back to the queue, and does not count an attempt.
  * timeouts: every task has one; on expiry the task is `timed_out` and its cancel flag is set (a handler must call ctx.check()).
  * parallel only across different places: at most one running task per place (local / tower).
  * priorities 1-9, 9 highest (same as the research queue), then oldest first.
  * every outcome is evaluated against what was expected (seconds, and the handler's own check) and recorded for the feedback step (2.5).
Statuses: queued, running, waiting (children running), done, failed, timed_out, cancelled."""
from __future__ import annotations

import concurrent.futures
import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .. import audit, gate, store
from . import resources, workspace

MAX_QUEUED = 200
TERMINAL = ("done", "failed", "timed_out", "cancelled")
ENGINE_KEY = "orch_engine"
TITLE_MAX, PARAMS_MAX, RESULT_MAX = 80, 2048, 8192
LEASE_SLACK_S = 30
YIELD_CHECK_S = 1.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orch_tasks (id INTEGER PRIMARY KEY, created REAL NOT NULL, updated REAL, kind TEXT NOT NULL, title TEXT NOT NULL, origin TEXT, person TEXT,
  priority INTEGER NOT NULL DEFAULT 5, status TEXT NOT NULL DEFAULT 'queued', parent_id INTEGER, params TEXT, plan TEXT, prefers TEXT, needs_model INTEGER NOT NULL DEFAULT 1,
  vram_gb REAL NOT NULL DEFAULT 0, mem_gb REAL NOT NULL DEFAULT 0, local_ok INTEGER NOT NULL DEFAULT 1, tower_ok INTEGER NOT NULL DEFAULT 1, timeout_s REAL NOT NULL DEFAULT 120,
  expected TEXT, actual TEXT, evaluation TEXT, result TEXT, error TEXT, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 2, yields INTEGER NOT NULL DEFAULT 0,
  started REAL, finished REAL, pid INTEGER, lease_until REAL, where_run TEXT, deferred_reason TEXT);
CREATE INDEX IF NOT EXISTS orch_tasks_status ON orch_tasks(status, priority);
"""


class Yield(BaseException):
    """The conversation (or memory pressure) needs the model: stop now, go back to the queue. BaseException so a handler's `except Exception` can't swallow it."""


class Cancelled(BaseException):
    """The task was cancelled or timed out; stop at once."""


@dataclass
class Handler:
    kind: str
    run: Callable[["Ctx"], dict]
    priority: int = 5
    prefers: str = "any"
    needs_model: bool = True
    vram_gb: float = 0.0
    mem_gb: float = 0.0
    timeout_s: float = 120.0
    expected_s: float = 30.0
    local_ok: bool = True
    tower_ok: bool = True
    max_attempts: int = 2
    decompose: Callable[[dict], list[dict]] | None = None
    plan: Callable[[dict], list[str]] | None = None
    evaluate: Callable[[dict, dict], dict] | None = None
    doc: str = ""


HANDLERS: dict[str, Handler] = {}


def register(h: Handler) -> None:
    HANDLERS[h.kind] = h


class Ctx:
    """What a handler gets: its task, where it runs, workspace helpers, and check() to call often (cooperative yield/cancel/timeout)."""

    def __init__(self, task: dict, where: str, cancel: threading.Event, yield_probe: Callable[[], str | None] | None, deadline: float):
        self.task, self.where, self.cancel, self.deadline = task, where, cancel, deadline
        self._probe, self._last = yield_probe, 0.0
        self.notes: list[str] = []

    def check(self) -> None:
        if self.cancel.is_set() or time.time() > self.deadline:
            raise Cancelled()
        if time.time() - self._last < YIELD_CHECK_S:
            return
        self._last = time.time()
        cur = get(self.task["id"])                      # a cancel from another process only changes the row
        if cur is None or cur["status"] == "cancelled":
            raise Cancelled()
        if self._probe and self.where == "local" and self.task["needs_model"]:
            why = self._probe()
            if why:
                raise Yield(why)

    def add(self, kind: str, content: str = "", **kw) -> dict:
        return workspace.add(self.task["id"], kind, content, **kw)

    def log(self, msg: str) -> None:
        self.notes.append(str(msg)[:200])


def _conn():
    c = store.conn()
    c.executescript(_SCHEMA)
    return c


def _row(r) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in ("params", "plan", "expected", "actual", "evaluation", "result"):
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except ValueError:
                pass
    return d


def get(task_id: int) -> dict | None:
    with _conn() as c:
        return _row(c.execute("SELECT * FROM orch_tasks WHERE id=?", (task_id,)).fetchone())


def list_(status: str | None = None, limit: int = 30) -> list[dict]:
    q, a = "SELECT * FROM orch_tasks", []
    if status:
        q += " WHERE status=?"
        a.append(status)
    with _conn() as c:
        return [_row(r) for r in c.execute(q + " ORDER BY id DESC LIMIT ?", (*a, limit))]


# ---- engine switch (paused by default) ----
def engine_state() -> dict:
    with _conn() as c:
        r = c.execute("SELECT value FROM meta WHERE key=?", (ENGINE_KEY,)).fetchone()
    try:
        d = json.loads(r[0]) if r else {}
    except ValueError:
        d = {}
    return {"running": bool(d.get("running", False)), "by": d.get("by"), "at": d.get("at")}


def set_engine(on: bool, by: str = "owner") -> dict:
    if on and not gate.allowed():
        return {"ok": False, "why": "Echo Evolve is closed (suspended or supervisor not answering)"}
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?,?)", (ENGINE_KEY, json.dumps({"running": bool(on), "by": by[:40], "at": round(time.time())})))
    audit.log("orchestrator.engine", actor=by, running=bool(on))
    return {"ok": True, "running": bool(on)}


# ---- intake / classify / priority / decompose / plan ----
def submit(kind: str, title: str, *, origin: str = "evolve", priority: int | None = None, person: str | None = None, params: dict | None = None,
           parent_id: int | None = None, expected_s: float | None = None) -> dict:
    h = HANDLERS.get(kind)
    if h is None:
        return {"ok": False, "why": f"unknown task kind {kind!r}"}
    if not gate.allowed():
        return {"ok": False, "why": "Echo Evolve is closed; no new tasks"}
    if person not in (None, "owner", "loved_one", "shared"):
        return {"ok": False, "why": "person must be owner, loved_one or shared"}
    ptxt = json.dumps(params or {}, sort_keys=True)
    if len(ptxt) > PARAMS_MAX:
        return {"ok": False, "why": "params too large"}
    title = (title or kind).strip()[:TITLE_MAX]
    pr = max(1, min(9, int(priority if priority is not None else h.priority)))
    now = time.time()
    with _conn() as c:
        dup = c.execute("SELECT id FROM orch_tasks WHERE kind=? AND title=? AND status IN ('queued','running','waiting') AND IFNULL(parent_id,0)=IFNULL(?,0)", (kind, title, parent_id)).fetchone()
        if dup:
            return {"ok": True, "id": dup["id"], "duplicate": True}
        if c.execute("SELECT COUNT(*) FROM orch_tasks WHERE status='queued'").fetchone()[0] >= MAX_QUEUED:
            return {"ok": False, "why": f"queue full ({MAX_QUEUED})"}
        tid = c.execute("INSERT INTO orch_tasks (created, updated, kind, title, origin, person, priority, parent_id, params, prefers, needs_model, vram_gb, mem_gb, local_ok, tower_ok, timeout_s, expected, max_attempts) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (now, now, kind, title, origin[:40], person, pr, parent_id, ptxt, h.prefers, int(h.needs_model), h.vram_gb, h.mem_gb, int(h.local_ok), int(h.tower_ok), h.timeout_s,
                         json.dumps({"seconds": expected_s or h.expected_s}), h.max_attempts)).lastrowid
    audit.log("orchestrator.task_submitted", actor=origin[:40], task=tid, kind=kind, priority=pr)
    t = get(tid)
    plan = ["run"]
    if h.plan:
        try:
            plan = [str(s)[:80] for s in h.plan(t)][:12] or plan
        except Exception:  # noqa: BLE001
            pass
    with _conn() as c:
        c.execute("UPDATE orch_tasks SET plan=? WHERE id=?", (json.dumps(plan), tid))
    return {"ok": True, "id": tid, "priority": pr, "plan": plan}


def cancel(task_id: int, by: str = "owner") -> dict:
    t = get(task_id)
    if t is None:
        return {"ok": False, "why": "unknown task"}
    if t["status"] in TERMINAL:
        return {"ok": False, "why": f"already {t['status']}"}
    _finish(task_id, "cancelled", error=f"cancelled by {by}")
    for ch in _children(task_id):
        if ch["status"] not in TERMINAL:
            _finish(ch["id"], "cancelled", error="parent cancelled")
    audit.log("orchestrator.task_cancelled", actor=by, task=task_id)
    return {"ok": True}


def _children(parent_id: int) -> list[dict]:
    with _conn() as c:
        return [_row(r) for r in c.execute("SELECT * FROM orch_tasks WHERE parent_id=?", (parent_id,))]


def _finish(task_id: int, status: str, *, result=None, error: str | None = None, actual=None, evaluation=None) -> None:
    now = time.time()
    rtxt = None if result is None else json.dumps(result, default=str)[:RESULT_MAX]
    with _conn() as c:
        c.execute("UPDATE orch_tasks SET status=?, updated=?, finished=?, result=COALESCE(?, result), error=?, actual=COALESCE(?, actual), evaluation=COALESCE(?, evaluation), pid=NULL, lease_until=NULL WHERE id=?",
                  (status, now, now, rtxt, (error or None) and error[:200], json.dumps(actual) if actual is not None else None, json.dumps(evaluation) if evaluation is not None else None, task_id))


# ---- restart safety ----
def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def recover(now: float | None = None) -> list[dict]:
    """Running tasks whose process is gone or whose lease expired are `interrupted`: back to the queue (attempt counted), or failed at max_attempts."""
    now, out = now or time.time(), []
    with _conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, pid, lease_until, attempts, max_attempts FROM orch_tasks WHERE status='running'")]
    for r in rows:
        mine_alive = r["pid"] == os.getpid() or _alive(r["pid"])
        expired = r["lease_until"] is not None and now > r["lease_until"]
        if mine_alive and not expired:
            continue
        why = "lease expired" if expired else "process gone"
        if r["attempts"] >= r["max_attempts"]:
            _finish(r["id"], "failed", error=f"interrupted ({why}); out of attempts")
            out.append({"id": r["id"], "to": "failed", "why": why})
        else:
            with _conn() as c:
                c.execute("UPDATE orch_tasks SET status='queued', updated=?, pid=NULL, lease_until=NULL, deferred_reason=? WHERE id=?", (now, f"interrupted ({why}); re-queued", r["id"]))
            out.append({"id": r["id"], "to": "queued", "why": why})
        audit.log("orchestrator.task_interrupted", task=r["id"], why=why)
    return out


# ---- the tick ----
def _pick(c, skip_where: set[str]) -> list[dict]:
    return [_row(r) for r in c.execute("SELECT * FROM orch_tasks WHERE status='queued' ORDER BY priority DESC, created LIMIT 20")]


def _default_yield_probe() -> str | None:
    s = resources.p_scheduler()
    if not s.get("reachable"):
        return "core not answering"
    if s.get("background") == "waiting":
        return str(s.get("reason") or "conversation")
    return None


def _run_one(task: dict, where: str, yield_probe) -> dict:
    h = HANDLERS[task["kind"]]
    now = time.time()
    attempts = task["attempts"] + 1
    with _conn() as c:
        c.execute("UPDATE orch_tasks SET status='running', started=?, updated=?, attempts=?, pid=?, lease_until=?, where_run=?, deferred_reason=NULL WHERE id=?",
                  (now, now, attempts, os.getpid(), now + task["timeout_s"] + LEASE_SLACK_S, where, task["id"]))
    cancel_ev = threading.Event()
    ctx = Ctx(task, where, cancel_ev, yield_probe, now + task["timeout_s"])
    box: dict = {}

    def work():
        try:
            box["result"] = h.run(ctx)
        except Yield as y:
            box["yield"] = str(y)
        except Cancelled:
            box["cancelled"] = True
        except Exception as e:  # noqa: BLE001
            box["error"] = f"{type(e).__name__}: {str(e)[:120]}"

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(task["timeout_s"])
    secs = round(time.time() - now, 3)
    actual = {"seconds": secs, "where": where, "attempt": attempts}
    if th.is_alive():
        cancel_ev.set()
        _finish(task["id"], "timed_out", error=f"no result within {task['timeout_s']:g} s", actual=actual)
        return {"id": task["id"], "status": "timed_out"}
    if "yield" in box:
        with _conn() as c:
            c.execute("UPDATE orch_tasks SET status='queued', updated=?, attempts=attempts-1, yields=yields+1, pid=NULL, lease_until=NULL, deferred_reason=? WHERE id=?",
                      (time.time(), f"yielded: {box['yield']}", task["id"]))
        return {"id": task["id"], "status": "yielded", "why": box["yield"]}
    if box.get("cancelled"):
        if get(task["id"])["status"] == "cancelled":
            _finish(task["id"], "cancelled", error="cancelled", actual=actual)
            return {"id": task["id"], "status": "cancelled"}
        _finish(task["id"], "timed_out", error=f"no result within {task['timeout_s']:g} s", actual=actual)
        return {"id": task["id"], "status": "timed_out"}
    if "error" in box:
        _finish(task["id"], "failed", error=box["error"], actual=actual, evaluation={"ok": False, "reason": "handler raised"})
        audit.log("orchestrator.task_failed", task=task["id"], kind=task["kind"], error=box["error"][:80])
        return {"id": task["id"], "status": "failed"}
    result = box.get("result") if isinstance(box.get("result"), dict) else {"value": box.get("result")}
    ev = _evaluate(h, task, result, secs)
    status = "done" if ev["ok"] else "failed"
    _finish(task["id"], status, result=result, actual=actual, evaluation=ev, error=None if ev["ok"] else ("evaluation failed: " + ev["reason"]))
    audit.log("orchestrator.task_" + status, task=task["id"], kind=task["kind"], seconds=secs)
    return {"id": task["id"], "status": status}


def _evaluate(h: Handler, task: dict, result: dict, secs: float) -> dict:
    ev = {"ok": result.get("ok", True) is not False, "reason": "" if result.get("ok", True) is not False else "handler reported not ok"}
    if h.evaluate:
        try:
            custom = h.evaluate(task, result) or {}
            ev["ok"] = ev["ok"] and bool(custom.get("ok", True))
            if custom.get("reason"):
                ev["reason"] = str(custom["reason"])[:160]
        except Exception as e:  # noqa: BLE001
            ev = {"ok": False, "reason": f"evaluator raised {type(e).__name__}"}
    exp = (task.get("expected") or {}).get("seconds") if isinstance(task.get("expected"), dict) else None
    ev["slow"] = bool(exp and secs > 2 * exp)
    ev["expected_seconds"], ev["actual_seconds"] = exp, secs
    return ev


def _settle_parents() -> None:
    with _conn() as c:
        parents = [dict(r) for r in c.execute("SELECT id FROM orch_tasks WHERE status='waiting'")]
    for p in parents:
        kids = _children(p["id"])
        if kids and all(k["status"] in TERMINAL for k in kids):
            counts: dict[str, int] = {}
            for k in kids:
                counts[k["status"]] = counts.get(k["status"], 0) + 1
            ok = counts.get("done", 0) == len(kids)
            _finish(p["id"], "done" if ok else "failed", result={"children": counts}, error=None if ok else "a sub-task did not finish", evaluation={"ok": ok, "reason": "" if ok else "children: " + json.dumps(counts)})


def tick(probes: dict | None = None, yield_probe=None, allowed: bool | None = None) -> dict:
    """One scheduling pass. Starts at most one task per place (local/tower), in parallel, and waits for them. Returns what happened and why nothing started."""
    out: dict = {"started": [], "deferred": [], "recovered": recover(), "why": None}
    if not engine_state()["running"]:
        out["why"] = "engine paused"
        return out
    if not (gate.allowed() if allowed is None else allowed):
        out["why"] = "Echo Evolve is closed"
        return out
    snap = resources.snapshot(probes)
    b = resources.budget(snap, allowed=True)
    out["budget"] = {"memory": b["memory"], "local": b["local"]["available"], "tower": b["tower"]["available"]}
    with _conn() as c:
        busy = {r[0] for r in c.execute("SELECT where_run FROM orch_tasks WHERE status='running'")}
        cands = _pick(c, busy)
    chosen: list[tuple[dict, str]] = []
    taken = set(busy)
    for t in cands:
        h = HANDLERS.get(t["kind"])
        if h is None:
            _finish(t["id"], "failed", error="no handler registered for this kind")
            continue
        if h.decompose and not t.get("plan_done") and not _children(t["id"]):
            try:
                subs = h.decompose(t) or []
            except Exception:  # noqa: BLE001
                subs = []
            if subs:
                for s in subs[:20]:
                    submit(s["kind"], s.get("title") or s["kind"], origin=f"task:{t['id']}", priority=s.get("priority", t["priority"]), person=t.get("person"), params=s.get("params"), parent_id=t["id"])
                with _conn() as c:
                    c.execute("UPDATE orch_tasks SET status='waiting', updated=? WHERE id=?", (time.time(), t["id"]))
                continue
        p = resources.place({"needs_model": bool(t["needs_model"]), "prefers": t["prefers"], "vram_gb": t["vram_gb"], "mem_gb": t["mem_gb"],
                             "local_ok": bool(t["local_ok"]), "tower_ok": bool(t["tower_ok"])}, b)
        if p["where"] == "deferred":
            with _conn() as c:
                c.execute("UPDATE orch_tasks SET deferred_reason=?, updated=? WHERE id=?", (p["why"][:200], time.time(), t["id"]))
            out["deferred"].append({"id": t["id"], "why": p["why"]})
            continue
        if p["where"] in taken:
            out["deferred"].append({"id": t["id"], "why": f"{p['where']} slot already in use"})
            continue
        taken.add(p["where"])
        chosen.append((t, p["where"]))
    probe = yield_probe if yield_probe is not None else _default_yield_probe
    if chosen:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(chosen)) as ex:
            futs = [ex.submit(_run_one, t, w, probe) for t, w in chosen]
            for (t, w), f in zip(chosen, futs):
                r = f.result()
                out["started"].append({**r, "where": w})
    _settle_parents()
    if not out["started"] and not out["deferred"]:
        out["why"] = "nothing queued"
    return out


def summary() -> dict:
    with _conn() as c:
        by = {r[0]: r[1] for r in c.execute("SELECT status, COUNT(*) FROM orch_tasks GROUP BY status")}
        oldest = c.execute("SELECT MIN(created) FROM orch_tasks WHERE status='queued'").fetchone()[0]
    return {"engine": engine_state(), "by_status": by, "oldest_queued_s": round(time.time() - oldest) if oldest else None,
            "recent": [{k: t[k] for k in ("id", "kind", "title", "status", "priority", "where_run", "deferred_reason", "error", "attempts", "yields")} for t in list_(None, 10)]}


# ---- built-in, harmless handlers (no model, nothing written outside Echo Evolve's own tables) ----
def _selftest(ctx: Ctx) -> dict:
    ctx.check()
    time.sleep(min(float((ctx.task.get("params") or {}).get("sleep", 0)), 5))
    ctx.check()
    return {"ok": True, "echo": (ctx.task.get("params") or {}).get("say", "ok")}


def _health_probe(ctx: Ctx) -> dict:
    from . import health
    r = health.run_probes()
    return {"ok": all(v["level"] != "failing" for v in r.values()), "levels": {k: v["level"] for k, v in r.items()}}


register(Handler("selftest", _selftest, priority=3, needs_model=False, timeout_s=15, expected_s=1, doc="Checks the engine itself; no model, no side effects."))
register(Handler("health_probe", _health_probe, priority=4, needs_model=False, timeout_s=15, expected_s=1, doc="Runs the module health probes."))


for _mod in ("reason", "feedback", "reflect", "procedures", "turn_checks"):     # these register their own handlers ("reason", "feedback_review", "reflect_review", "procedure_snapshot"); a failure to import one must never stop the engine
    try:
        __import__(f"{__package__}.{_mod}")
    except Exception:  # noqa: BLE001
        pass
