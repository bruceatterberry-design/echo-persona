"""Cognitive feedback for the Orchestrator (step 2.5): compare what was EXPECTED with what HAPPENED, find reasoning and scheduling that isn't working, name knowledge gaps,
and hand improvement suggestions to the owner through the existing PIN-gated proposal system. It READS the task table (tasks.py) and the reasoning log (reason.py) and writes only its
own tables. It never changes a setting, a prompt, a tunable or a task; a proposal is text that waits for the owner.

Honesty rules (tested):
  * No finding without enough data: every rule needs MIN_N samples; below that the report says how many more are needed. Nothing is inferred from a handful of runs.
  * Speed is not quality and length is not intelligence: reasoning findings report resolution (did the uncertainty go away?), not "faster = better" or "longer = better".
  * Findings carry the numbers they rest on and name no conversation text (the reasoning log holds only hashes and numbers; gap titles are Evolve's own task titles and must pass the outbound guard).
  * Limits on proposals: at most 3 new per run, none for a finding already proposed, none for something the owner rejected in the last 14 days, never class `protected`.
  * Knowledge gaps are NOT queued for research automatically: the owner (or a CLI call of his) queues them."""
from __future__ import annotations

import json
import statistics
import time

from .. import audit, gate, proposals, store
from ..social import guard
from . import reason, tasks, workspace

MIN_N = 5
T = {"slow_share": 0.30, "fail_share": 0.25, "fail_high": 0.50, "timeout_min": 3, "yield_min": 3, "yield_per_attempt": 0.5, "starved_s": 86400, "starved_min": 3,
     "s2_review_share": 0.50, "escalate_share": 0.60, "escalate_min": 10, "disagree_share": 0.40, "no_indep_share": 0.80, "stuck_repeats": 3, "gaps_min": 3}
SEVERITY = {"low": 0, "medium": 1, "high": 2}
COOLDOWN_S = 14 * 86400
MAX_NEW = 3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orch_feedback (id INTEGER PRIMARY KEY, first_seen REAL NOT NULL, last_seen REAL NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL, severity TEXT NOT NULL,
  metric TEXT, detail TEXT, status TEXT NOT NULL DEFAULT 'open', proposal_id INTEGER, seen INTEGER NOT NULL DEFAULT 1, fingerprint TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS orch_gaps (id INTEGER PRIMARY KEY, task_id INTEGER UNIQUE, title TEXT NOT NULL, why TEXT, first_seen REAL NOT NULL, status TEXT NOT NULL DEFAULT 'open', curiosity_id INTEGER);
"""


def _conn():
    c = tasks._conn()
    c.executescript(reason._SCHEMA)
    c.executescript(workspace._SCHEMA)
    c.executescript(_SCHEMA)
    return c


def _med(xs):
    return round(statistics.median(xs), 3) if xs else None


def _rows(sql: str, args=()) -> list[dict]:
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, args)]


# ---------- measurement ----------
def perf_by_kind(days: float = 7, now: float | None = None) -> list[dict]:
    """Expected vs actual, per task kind, over the window. Only finished tasks count for timing."""
    now = now or time.time()
    out = []
    for kind in sorted({r["kind"] for r in _rows("SELECT DISTINCT kind FROM orch_tasks")}):
        rows = _rows("SELECT * FROM orch_tasks WHERE kind=? AND created>=?", (kind, now - days * 86400))
        if not rows:
            continue
        fin = [r for r in rows if r["status"] in ("done", "failed", "timed_out")]
        exp, act, slow = [], [], 0
        for r in fin:
            ev = json.loads(r["evaluation"]) if r["evaluation"] else {}
            if ev.get("expected_seconds") and ev.get("actual_seconds") is not None:
                exp.append(ev["expected_seconds"])
                act.append(ev["actual_seconds"])
                slow += bool(ev.get("slow"))
        bad = [r for r in fin if r["status"] in ("failed", "timed_out")]
        out.append({"kind": kind, "n": len(rows), "finished": len(fin), "done": sum(r["status"] == "done" for r in fin), "failed": sum(r["status"] == "failed" for r in fin),
                    "timed_out": sum(r["status"] == "timed_out" for r in fin), "fail_share": round(len(bad) / len(fin), 3) if fin else None,
                    "timed": len(act), "median_expected_s": _med(exp), "median_actual_s": _med(act), "slow_share": round(slow / len(act), 3) if act else None,
                    "yields": sum(r["yields"] for r in rows), "attempts": sum(r["attempts"] for r in rows),
                    "errors": _top([(r["error"] or "").split(":")[0][:40] for r in bad if r["error"]])})
    return out


def _top(xs, k=3):
    d: dict = {}
    for x in xs:
        d[x] = d.get(x, 0) + 1
    return sorted(d.items(), key=lambda kv: -kv[1])[:k]


def reasoning_stats(days: float = 7, now: float | None = None) -> dict:
    now = now or time.time()
    rows = _rows("SELECT * FROM orch_reason_log WHERE t>=? AND cache_hit=0", (now - days * 86400,))
    hits = _rows("SELECT COUNT(*) n FROM orch_reason_log WHERE t>=? AND cache_hit=1", (now - days * 86400,))[0]["n"]
    s1 = [r for r in rows if r["pathway"] == "system1"]
    s2 = [r for r in rows if r["pathway"] == "system2"]
    judged = [r for r in s2 if r["verdict"]]
    def avg(rs, k):
        v = [r[k] for r in rs if r[k] is not None]
        return round(sum(v) / len(v), 1) if v else None
    return {"answers": len(rows), "cache_hits": hits, "system1": len(s1), "system2": len(s2), "escalation_share": round(len(s2) / len(rows), 3) if rows else None,
            "s2_needs_review_share": round(sum(r["needs_review"] for r in s2) / len(s2), 3) if s2 else None,
            "s2_resolved": sum(not r["needs_review"] for r in s2), "judged": len(judged),
            "disagree_share": round(sum(r["verdict"] == "disagree" for r in judged) / len(judged), 3) if judged else None,
            "s2_not_independent_share": round(sum(not r["independent"] for r in s2) / len(s2), 3) if s2 else None,
            "avg_ms_s1": avg(s1, "ms"), "avg_ms_s2": avg(s2, "ms"), "avg_calls_s2": avg(s2, "calls"), "avg_conf_s2": avg(s2, "confidence")}


# ---------- detection (pure: reads, returns findings) ----------
def detect(days: float = 7, now: float | None = None, t: dict | None = None) -> dict:
    t = {**T, **(t or {})}
    now = now or time.time()
    F: list[dict] = []
    need: list[str] = []

    def add(kind, subject, severity, metric, detail):
        F.append({"kind": kind, "subject": subject, "severity": severity, "metric": metric, "detail": detail})

    for k in perf_by_kind(days, now):
        if k["finished"] < MIN_N:
            need.append(f"task kind '{k['kind']}': {MIN_N - k['finished']} more finished runs")
            continue
        if k["fail_share"] is not None and k["fail_share"] >= t["fail_share"]:
            add("failing_kind", k["kind"], "high" if k["fail_share"] >= t["fail_high"] else "medium",
                {"n": k["finished"], "fail_share": k["fail_share"], "timed_out": k["timed_out"], "top_errors": k["errors"]},
                f"{k['kind']} tasks fail or time out {k['fail_share']:.0%} of the time ({k['finished']} runs)")
        if k["timed_out"] >= t["timeout_min"] and k["timed_out"] / k["finished"] >= 0.2:
            add("timeouts", k["kind"], "medium", {"timed_out": k["timed_out"], "n": k["finished"]}, f"{k['timed_out']} of {k['finished']} {k['kind']} runs hit their timeout")
        if k["timed"] >= MIN_N and k["slow_share"] is not None and k["slow_share"] >= t["slow_share"]:
            add("slow_kind", k["kind"], "low", {"n": k["timed"], "slow_share": k["slow_share"], "median_expected_s": k["median_expected_s"], "median_actual_s": k["median_actual_s"]},
                f"{k['kind']} takes about {k['median_actual_s']} s against an expected {k['median_expected_s']} s (more than double in {k['slow_share']:.0%} of runs)")
        if k["yields"] >= t["yield_min"] and k["attempts"] and k["yields"] / (k["attempts"] + k["yields"]) >= t["yield_per_attempt"]:
            add("yield_pressure", k["kind"], "medium", {"yields": k["yields"], "attempts": k["attempts"]}, f"{k['kind']} keeps giving way to the conversation ({k['yields']} yields, {k['attempts']} attempts)")
    # starved queue
    q = _rows("SELECT id, created, deferred_reason FROM orch_tasks WHERE status='queued' AND created<?", (now - t["starved_s"],))
    if len(q) >= t["starved_min"]:
        add("starved_queue", "queue", "medium", {"waiting": len(q), "oldest_h": round((now - min(r["created"] for r in q)) / 3600, 1),
                                                "reasons": _top([(r["deferred_reason"] or "no reason recorded")[:60] for r in q])},
            f"{len(q)} tasks have waited more than a day")
    # reasoning
    rs = reasoning_stats(days, now)
    if rs["system2"] >= MIN_N and rs["s2_needs_review_share"] is not None and rs["s2_needs_review_share"] >= t["s2_review_share"]:
        add("deliberation_unresolved", "system2", "medium", {k: rs[k] for k in ("system2", "s2_needs_review_share", "s2_resolved", "avg_ms_s2", "avg_calls_s2", "avg_conf_s2")},
            f"{rs['s2_needs_review_share']:.0%} of deliberate answers still need a person's review (spending about {rs['avg_ms_s2']} ms and {rs['avg_calls_s2']} calls each): deliberation isn't resolving the uncertainty")
    elif rs["system2"] < MIN_N and rs["system2"]:
        need.append(f"deliberate answers: {MIN_N - rs['system2']} more")
    if rs["answers"] >= t["escalate_min"] and rs["escalation_share"] is not None and rs["escalation_share"] >= t["escalate_share"]:
        add("over_escalation", "system1", "low", {"answers": rs["answers"], "escalation_share": rs["escalation_share"], "avg_ms_s1": rs["avg_ms_s1"], "avg_ms_s2": rs["avg_ms_s2"]},
            f"{rs['escalation_share']:.0%} of questions escalate to deliberate reasoning: the fast pathway or the evidence given to it may be too weak")
    if rs["judged"] >= MIN_N and rs["disagree_share"] is not None and rs["disagree_share"] >= t["disagree_share"]:
        add("draft_overturned", "evaluator", "medium", {"judged": rs["judged"], "disagree_share": rs["disagree_share"]},
            f"the reviewer disagreed with {rs['disagree_share']:.0%} of deliberate drafts ({rs['judged']} reviews)")
    if rs["system2"] >= MIN_N and rs["s2_not_independent_share"] is not None and rs["s2_not_independent_share"] >= t["no_indep_share"]:
        add("no_independent_review", "evaluator", "low", {"system2": rs["system2"], "not_independent_share": rs["s2_not_independent_share"]},
            f"{rs['s2_not_independent_share']:.0%} of deliberate answers were reviewed by the same model that wrote them")
    # stuck questions (hashes only)
    for r in _rows("SELECT qhash, COUNT(*) n, SUM(needs_review) nr FROM orch_reason_log WHERE t>=? AND cache_hit=0 AND qhash IS NOT NULL GROUP BY qhash HAVING n>=?", (now - days * 86400, t["stuck_repeats"])):
        if r["nr"] >= 2:
            add("stuck_question", r["qhash"][:12], "medium", {"asked": r["n"], "unresolved": r["nr"]}, f"one question was asked {r['n']} times and stayed unresolved {r['nr']} times")
    return {"findings": F, "need_more_data": need, "reasoning": rs}


# ---------- knowledge gaps ----------
def find_gaps(days: float = 14, now: float | None = None) -> list[dict]:
    """Reasoning tasks that ended uncertain with nothing to stand on (speculative, flagged for review, no evidence in the workspace), plus unresolved contradictions."""
    now = now or time.time()
    out = []
    for r in _rows("SELECT id, title, result FROM orch_tasks WHERE kind='reason' AND status IN ('done','failed') AND created>=?", (now - days * 86400,)):
        try:
            res = json.loads(r["result"]) if r["result"] else {}
        except ValueError:
            continue
        if not res.get("needs_review") or res.get("claim_class") != "speculative":
            continue
        ev = _rows("SELECT COUNT(*) n FROM orch_workspace WHERE task_id=? AND kind='evidence'", (r["id"],))[0]["n"]
        contra = _rows("SELECT COUNT(*) n FROM orch_workspace WHERE task_id=? AND contradicts IS NOT NULL AND resolved=0", (r["id"],))[0]["n"]
        if ev == 0 or contra:
            out.append({"task_id": r["id"], "title": r["title"][:80], "why": "unresolved contradiction" if contra else "no evidence to answer from"})
    return out


# ---------- persistence ----------
def analyze(days: float = 7, now: float | None = None, t: dict | None = None) -> dict:
    """Detect, record (upsert by fingerprint), and clear findings that no longer hold. Changes nothing outside the orch_feedback / orch_gaps tables."""
    now = now or time.time()
    d = detect(days, now, t)
    gaps = find_gaps(max(days, 14), now)            # read BEFORE the write transaction below: a second connection inside it would lock against itself
    seen = set()
    with _conn() as c:
        for f in d["findings"]:
            fp = f"{f['kind']}:{f['subject']}"
            seen.add(fp)
            r = c.execute("SELECT id, status FROM orch_feedback WHERE fingerprint=?", (fp,)).fetchone()
            if r:
                c.execute("UPDATE orch_feedback SET last_seen=?, severity=?, metric=?, detail=?, seen=seen+1, status=CASE WHEN status='cleared' THEN 'open' ELSE status END WHERE id=?",
                          (now, f["severity"], json.dumps(f["metric"]), f["detail"][:300], r["id"]))
            else:
                c.execute("INSERT INTO orch_feedback (first_seen, last_seen, kind, subject, severity, metric, detail, fingerprint) VALUES (?,?,?,?,?,?,?,?)",
                          (now, now, f["kind"], f["subject"], f["severity"], json.dumps(f["metric"]), f["detail"][:300], fp))
        for r in c.execute("SELECT id, fingerprint FROM orch_feedback WHERE status='open'").fetchall():
            if r["fingerprint"] not in seen:
                c.execute("UPDATE orch_feedback SET status='cleared' WHERE id=?", (r["id"],))
        new_gaps = 0
        for g in gaps:
            if not guard.outbound(g["title"], max_len=10**6)[0]:
                continue                                           # a private-looking title is never recorded
            if c.execute("INSERT OR IGNORE INTO orch_gaps (task_id, title, why, first_seen) VALUES (?,?,?,?)", (g["task_id"], g["title"], g["why"], now)).rowcount:
                new_gaps += 1
        n_open = c.execute("SELECT COUNT(*) FROM orch_gaps WHERE status='open'").fetchone()[0]
        if n_open >= {**T, **(t or {})}["gaps_min"]:
            fp = "knowledge_gaps:open"
            seen.add(fp)
            detail = f"{n_open} questions ended uncertain with nothing to answer from"
            if c.execute("SELECT 1 FROM orch_feedback WHERE fingerprint=?", (fp,)).fetchone():
                c.execute("UPDATE orch_feedback SET last_seen=?, metric=?, detail=?, seen=seen+1, status=CASE WHEN status='cleared' THEN 'open' ELSE status END WHERE fingerprint=?", (now, json.dumps({"open_gaps": n_open}), detail, fp))
            else:
                c.execute("INSERT INTO orch_feedback (first_seen, last_seen, kind, subject, severity, metric, detail, fingerprint) VALUES (?,?,?,?,?,?,?,?)",
                          (now, now, "knowledge_gaps", "open", "medium", json.dumps({"open_gaps": n_open}), detail, fp))
    with store.conn() as c:
        c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('orch_feedback_last', ?)", (json.dumps({"t": round(now), "findings": len(d["findings"]), "need_more_data": d["need_more_data"][:6]}),))
    return {"findings": len(d["findings"]), "new_gaps": new_gaps, "need_more_data": d["need_more_data"], "reasoning": d["reasoning"]}


def last_review() -> dict | None:
    with store.conn() as c:
        r = c.execute("SELECT value FROM meta WHERE key='orch_feedback_last'").fetchone()
    try:
        return json.loads(r[0]) if r else None
    except ValueError:
        return None


def report(include_cleared: bool = False) -> dict:
    sts = ("open", "proposed") if not include_cleared else ("open", "proposed", "cleared", "dismissed")
    fs = _rows(f"SELECT * FROM orch_feedback WHERE status IN ({','.join('?' * len(sts))}) ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, last_seen DESC", sts)
    for f in fs:
        f["metric"] = json.loads(f["metric"]) if f["metric"] else {}
    return {"findings": fs, "gaps": _rows("SELECT id, task_id, title, why, status FROM orch_gaps WHERE status='open' ORDER BY id DESC LIMIT 20"),
            "by_kind": perf_by_kind(), "reasoning": reasoning_stats()}


def dismiss(finding_id: int, by: str = "owner") -> bool:
    with _conn() as c:
        ok = c.execute("UPDATE orch_feedback SET status='dismissed' WHERE id=? AND status IN ('open','proposed','cleared')", (finding_id,)).rowcount > 0
    if ok:
        audit.log("orchestrator.feedback_dismissed", actor=by, finding=finding_id)
    return ok


def dismiss_gap(gap_id: int) -> bool:
    with _conn() as c:
        return c.execute("UPDATE orch_gaps SET status='dismissed' WHERE id=? AND status='open'", (gap_id,)).rowcount > 0


def queue_gap(gap_id: int, by: str = "owner") -> dict:
    """the owner's call, never automatic: put one gap into the existing research queue (which has its own priorities, caps, quiet hours and guards)."""
    if not gate.allowed():
        return {"ok": False, "why": "Echo Evolve is closed"}
    with _conn() as c:
        g = c.execute("SELECT * FROM orch_gaps WHERE id=? AND status='open'", (gap_id,)).fetchone()
    if not g:
        return {"ok": False, "why": "no such open gap"}
    from .. import curiosity
    r = curiosity.enqueue(g["title"], origin=f"orchestrator-gap:{by}"[:40], priority=3)
    if r.get("ok") or r.get("id"):
        with _conn() as c:
            c.execute("UPDATE orch_gaps SET status='queued', curiosity_id=? WHERE id=?", (r.get("id"), gap_id))
        audit.log("orchestrator.gap_queued", actor=by, gap=gap_id)
    return r


# ---------- proposals ----------
TEMPLATES = {
    "failing_kind": ("Investigate failing '{s}' tasks", "Find why {s} tasks fail or time out (top errors are in the benchmark field) and fix the cause, or lengthen its timeout only if the work is healthy but slow.", "production"),
    "timeouts": ("Review the timeout of '{s}' tasks", "Check whether {s} hangs or just needs longer; adjust the handler's timeout or add cooperative ctx.check() calls so it can stop cleanly.", "low"),
    "slow_kind": ("Recalibrate the expected time of '{s}' tasks", "Expected times are the handler author's estimate. Set expected_s for {s} to the observed median (benchmark field) so 'slow' means something, or find what makes it slower than assumed.", "low"),
    "yield_pressure": ("Give '{s}' tasks a quieter window or the Tower", "{s} keeps yielding to the conversation. Run it in quiet hours, or prefer the Tower for it (needs the Tower's 10 GB budget to fit).", "low"),
    "starved_queue": ("Look at why queued tasks are starving", "Tasks have waited over a day; the deferral reasons are in the benchmark field. Free the blocking resource or change when they may run.", "low"),
    "deliberation_unresolved": ("Deliberate reasoning is not resolving uncertainty", "Most System 2 answers still need review. Candidates: better evidence for these questions, an independent evaluator, or a different escalation rule. Not 'think longer': measure resolution, not length.", "low"),
    "over_escalation": ("Most questions escalate to deliberate reasoning", "Review the System 1 prompt and the evidence supplied, or raise the confidence threshold only if the escalated answers turn out no better than the first ones.", "low"),
    "draft_overturned": ("The reviewer often overturns deliberate drafts", "Compare drafts and reviews on the overturned cases to see whether the drafting prompt, the evidence, or the reviewer is at fault.", "low"),
    "no_independent_review": ("Reviews are mostly self-reviews", "Deliberate answers are mostly checked by the model that wrote them. Allowing the Claude evaluator for System 2 only would give independent review (a few calls a day against the 30-call cap, your decision).", "low"),
    "stuck_question": ("A question keeps coming back unresolved", "The same question was asked repeatedly and never resolved. It likely needs new information (research) or a decision from you, not more reasoning.", "low"),
    "knowledge_gaps": ("Several questions ended with nothing to answer from", "Review the open gaps (python -m evolve orch gaps) and choose which deserve research; none are queued automatically.", "low"),
}


def propose(max_new: int = MAX_NEW, now: float | None = None) -> dict:
    """File proposals for open medium/high findings. Creating a proposal changes nothing; approving one needs the owner's PIN."""
    now = now or time.time()
    if not gate.allowed():
        return {"ok": False, "why": "Echo Evolve is closed", "created": []}
    created, skipped = [], []
    cands = [f for f in report()["findings"] if f["status"] == "open" and SEVERITY[f["severity"]] >= 1 and f["proposal_id"] is None]
    cands.sort(key=lambda f: -SEVERITY[f["severity"]])
    for f in cands:
        if len(created) >= max_new:
            break
        tpl = TEMPLATES.get(f["kind"])
        if not tpl:
            continue
        title = "Feedback: " + tpl[0].format(s=f["subject"])
        with store.conn() as c:
            rej = c.execute("SELECT 1 FROM proposals WHERE title=? AND status='rejected' AND decided>?", (title[:200], now - COOLDOWN_S)).fetchone()
        if rej:
            skipped.append({"finding": f["id"], "why": "rejected in the last 14 days"})
            continue
        pid = proposals.add({"title": title, "problem": f["detail"] + " (window: last 7 days)", "solution": tpl[1].format(s=f["subject"]), "files": [], "deps": [],
                             "benefits": "Unmeasured. Any change must show a measured improvement before it is kept.", "risks": "A suggestion only; nothing was changed.",
                             "benchmark": json.dumps(f["metric"])[:1500] + "  Re-check with: python -m evolve orch feedback", "rollback": "Nothing to roll back: this proposal changes nothing until you approve and a separate change is made.",
                             "risk_class": tpl[2] if tpl[2] in ("low", "production") else "production"})
        if pid is None:
            skipped.append({"finding": f["id"], "why": "an identical proposal is already pending"})
            continue
        with _conn() as c:
            c.execute("UPDATE orch_feedback SET status='proposed', proposal_id=? WHERE id=?", (pid, f["id"]))
        created.append({"finding": f["id"], "proposal": pid, "title": title})
        audit.log("orchestrator.feedback_proposed", finding=f["id"], proposal=pid)
    return {"ok": True, "created": created, "skipped": skipped}


# ---------- engine handler (read-only analysis; proposals only if asked) ----------
def _handler(ctx) -> dict:
    p = ctx.task.get("params") or {}
    r = analyze(float(p.get("days", 7)))
    out = {"ok": True, "findings": r["findings"], "new_gaps": r["new_gaps"], "need_more_data": r["need_more_data"]}
    if p.get("propose"):
        out["proposals"] = propose()["created"]
    return out


tasks.register(tasks.Handler("feedback_review", _handler, priority=2, needs_model=False, timeout_s=60, expected_s=2, doc="Compares expected and actual results and files suggestions; changes nothing."))
