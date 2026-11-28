"""Procedural statistics (Directive Stage 3, step 3.5): how well Echo's repeatable procedures work, MEASURED. REPORT ONLY: nothing here promotes, registers, shortcuts, executes or changes anything
(no controller, tool, lesson or skill is touched; there is not even a proposal path). It reads, computes, and stores its own history in Echo Evolve's database.

Three sources, reusing what exists instead of re-deriving it:
  * conversation procedures: Echo's per-turn records (data/workspace.sqlite, no message text) grouped by core/skills.py signatures ("research: web_search -> read_webpage"): count, success
    (no LLM error, every tool ok), LLM calls per turn, median time to first word, median total time, last used, which tool fails.
  * task procedures: Echo Evolve's own task kinds (orchestrator task table): finished runs, success rate, median seconds, yields, model calls, last used.
  * reply rules: the owner-approved lessons with the verdict core/development.py gives them (working / not working / unclear), read-only.
Honesty: a rate is only called a rate with at least 5 runs (`enough`); trends compare daily snapshots and call a change only when both sides have enough runs and it moved by 15 points or more;
`candidate` / `could_shortcut` are core/skills.py's own flags, shown as information.
Privacy: the loved one's turns (speaker == loved_one) are excluded from every non-the loved one view and counted as withheld; the stored history never contains them; her own view is live only and never stored.
Unidentified and typed turns are included in the owner's view: core/privacy already treats them as non-the loved one, and these statistics carry no text."""
from __future__ import annotations

import json
import statistics
import time

from .. import audit, gate, store
from . import feedback, tasks

MIN_RUNS = 5
TREND_MIN_DELTA = 0.15
RECENT_DAYS = 7
SNAPSHOT_KEEP_DAYS = 120

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orch_procstat (id INTEGER PRIMARY KEY, taken REAL NOT NULL, day TEXT NOT NULL, source TEXT NOT NULL, name TEXT NOT NULL, n INTEGER NOT NULL, successes INTEGER NOT NULL,
  rate REAL, cost TEXT, last_used REAL, UNIQUE(day, source, name));
"""


def _conn():
    c = feedback._conn()
    c.executescript(_SCHEMA)
    return c


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def _med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def _viewer_split(records: list[dict], viewer: str | None) -> tuple[list[dict], int]:
    """(records this viewer may count, number withheld). Non-the loved one viewers never see the loved one's turns; the loved one sees only hers."""
    if viewer == "loved_one":
        mine = [r for r in records if r.get("speaker") == "loved_one"]
    else:
        mine = [r for r in records if r.get("speaker") != "loved_one"]
    return mine, len(records) - len(mine)


def _conversation(records: list[dict], now: float) -> list[dict]:
    from core import skills
    groups: dict[str, list[dict]] = {}
    for r in records:
        sig = skills.signature(r)
        if sig:
            groups.setdefault(sig, []).append(r)
    out = []
    for sig, rs in groups.items():
        n = len(rs)
        good = sum(skills.ok(r) for r in rs)
        bad_tools: dict[str, int] = {}
        for r in rs:
            for t in r.get("tools") or []:
                if not t.endswith(":ok"):
                    bad_tools[t.split(":")[0]] = bad_tools.get(t.split(":")[0], 0) + 1
        stamps = [r.get("started") for r in rs if r.get("started")]
        recent = [r for r in rs if r.get("started") and now - r["started"] <= RECENT_DAYS * 86400]
        calls = [r.get("llm_calls") or 1 for r in rs]
        tooly = "(no tools)" not in sig
        out.append({"source": "conversation", "name": sig, "n": n, "successes": good, "rate": round(good / n, 3) if n >= MIN_RUNS else None, "enough": n >= MIN_RUNS,
                    "recent_runs": len(recent), "last_used": max(stamps) if stamps else None, "first_used": min(stamps) if stamps else None,
                    "cost": {"llm_calls_mean": round(statistics.mean(calls), 2), "first_ms_median": _med([r.get("first_ms") for r in rs]), "total_ms_median": _med([r.get("total_ms") for r in rs]),
                             "prompt_tokens_median": _med([r.get("prompt_tokens") for r in rs])},
                    "failing_tools": sorted(bad_tools.items(), key=lambda kv: -kv[1])[:3],
                    "skills_flags": {"candidate": bool(tooly and n >= skills.MIN_COUNT and good / n >= skills.MIN_SUCCESS), "could_shortcut": bool(tooly and statistics.mean(calls) > 1)}})
    return sorted(out, key=lambda p: -p["n"])


def _tasks(days: float, now: float) -> list[dict]:
    perf = {k["kind"]: k for k in feedback.perf_by_kind(days, now)}
    with _conn() as c:
        last = {r["kind"]: r["m"] for r in c.execute("SELECT kind, MAX(COALESCE(finished, created)) m FROM orch_tasks GROUP BY kind")}
        calls = {r["kind"]: r["s"] for r in c.execute("SELECT t.kind, SUM(l.calls) s FROM orch_reason_log l JOIN orch_tasks t ON t.id=l.task_id GROUP BY t.kind")}
    out = []
    for kind, k in sorted(perf.items()):
        fin = k["finished"]
        out.append({"source": "task", "name": kind, "n": fin, "successes": k["done"], "rate": round(k["done"] / fin, 3) if fin >= MIN_RUNS else None, "enough": fin >= MIN_RUNS,
                    "recent_runs": None, "last_used": last.get(kind), "first_used": None,
                    "cost": {"median_seconds": k["median_actual_s"], "expected_seconds": k["median_expected_s"], "yields": k["yields"], "model_calls": calls.get(kind)},
                    "failing_tools": [list(e) for e in k["errors"]], "skills_flags": {}})
    return out


def _rules() -> list[dict]:
    from .. import lessons
    out = []
    verdicts = lessons._verdicts()
    for l in lessons._lessons():
        if not isinstance(l, dict) or not l.get("active", True):
            continue
        out.append({"source": "rule", "id": l.get("id"), "name": f"reply rule #{l.get('id')}", "verdict": verdicts.get(l.get("id"), "unknown"), "created": l.get("created")})
    return out


def collect(viewer: str | None = "owner", days: float = 30.0, now: float | None = None, records: list[dict] | None = None) -> dict:
    """Live statistics for one viewer. `records` is injectable for tests; by default the real per-turn records are read (read-only)."""
    now = now or time.time()
    if records is None:
        try:
            from .. import perf
            records = perf.load(days)
        except Exception:  # noqa: BLE001
            records = []
    mine, withheld = _viewer_split(records, viewer)
    out = {"viewer": viewer, "days": days, "turns": len(mine), "withheld_turns": withheld, "conversation": _conversation(mine, now),
           "tasks": _tasks(days, now) if viewer != "loved_one" else [], "rules": _rules() if viewer != "loved_one" else []}
    return out


# ---------- stored history (never contains the loved one's turns) ----------
def snapshot(now: float | None = None, records: list[dict] | None = None, days: float = 30.0) -> dict:
    """Store today's statistics (at most one snapshot per procedure per day; re-running replaces today's row). Old snapshots are pruned after 120 days."""
    if not gate.allowed():
        return {"ok": False, "why": "Echo Evolve is closed"}
    now = now or time.time()
    data = collect("owner", days, now, records)                  # the non-the loved one view: what is stored is never the loved one's
    rows = [(now, _day(now), p["source"], p["name"], p["n"], p["successes"], p["rate"], json.dumps(p["cost"]), p["last_used"]) for p in data["conversation"] + data["tasks"]]
    with _conn() as c:
        for r in rows:
            c.execute("INSERT OR REPLACE INTO orch_procstat (taken, day, source, name, n, successes, rate, cost, last_used) VALUES (?,?,?,?,?,?,?,?,?)", r)
        c.execute("DELETE FROM orch_procstat WHERE taken < ?", (now - SNAPSHOT_KEEP_DAYS * 86400,))
    audit.log("procedures.snapshot", rows=len(rows))
    return {"ok": True, "rows": len(rows), "day": _day(now)}


def history(source: str, name: str, limit: int = 30) -> list[dict]:
    with _conn() as c:
        return [dict(r) for r in c.execute("SELECT day, n, successes, rate, last_used FROM orch_procstat WHERE source=? AND name=? ORDER BY day DESC LIMIT ?", (source, name, limit))]


def trends(now: float | None = None) -> list[dict]:
    """Latest snapshot vs the previous one for each procedure. A change is only called when BOTH have enough runs and it moved by 15 points or more."""
    with _conn() as c:
        days = [r[0] for r in c.execute("SELECT DISTINCT day FROM orch_procstat ORDER BY day DESC LIMIT 2")]
        if not days:
            return []
        latest = {(r["source"], r["name"]): dict(r) for r in c.execute("SELECT * FROM orch_procstat WHERE day=?", (days[0],))}
        prev = {(r["source"], r["name"]): dict(r) for r in c.execute("SELECT * FROM orch_procstat WHERE day=?", (days[1],))} if len(days) > 1 else {}
    out = []
    for key, cur in sorted(latest.items()):
        old = prev.get(key)
        verdict, delta = "no earlier snapshot", None
        if old is not None:
            if cur["n"] >= MIN_RUNS and old["n"] >= MIN_RUNS and cur["rate"] is not None and old["rate"] is not None:
                delta = round(cur["rate"] - old["rate"], 3)
                verdict = "improving" if delta >= TREND_MIN_DELTA else "degrading" if delta <= -TREND_MIN_DELTA else "steady"
            else:
                verdict = "not enough runs to say"
        elif len(days) > 1:
            verdict = "new since the previous snapshot"
        out.append({"source": key[0], "name": key[1], "day": days[0], "previous_day": days[1] if len(days) > 1 else None, "rate": cur["rate"], "delta": delta, "verdict": verdict, "n": cur["n"]})
    return out


def report(viewer: str | None = "owner", days: float = 30.0, now: float | None = None, records: list[dict] | None = None) -> dict:
    data = collect(viewer, days, now, records)
    thin = [p["name"] for p in data["conversation"] + data["tasks"] if not p["enough"]]
    return {**data, "trends": trends(now) if viewer != "loved_one" else [], "not_enough_runs": thin[:20],
            "note": "Report only. Nothing is promoted, shortcut, registered or executed from here; `candidate` and `could_shortcut` are core/skills.py's own flags, shown as information."}


def _handler(ctx) -> dict:
    r = snapshot()
    return {"ok": bool(r.get("ok")), **{k: v for k, v in r.items() if k != "ok"}}


tasks.register(tasks.Handler("procedure_snapshot", _handler, priority=2, needs_model=False, timeout_s=60, expected_s=2, doc="Stores today's procedure statistics; changes nothing else."))
