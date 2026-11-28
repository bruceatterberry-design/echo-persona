"""Reflective memory (Directive Stage 3, step 3.4): what Echo Evolve has learned ABOUT ITS OWN REASONING AND WORK, kept apart from the owner's memories.
It lives in Echo Evolve's own SQLite (table orch_reflect). Nothing here can write into Echo's memory (memory.sqlite): there is no promotion path, by design.

Rules (tested):
  * An insight must CITE EVIDENCE that exists (a feedback finding, a task, a reasoning-log row, a proposal, or an aggregate window of at least 5 samples). No evidence, no insight.
  * Its claim class is computed, never chosen: `inferred` when the evidence is a finding or an aggregate window or at least two items, else `speculative`. It can NEVER be verified or user_provided,
    and confidence is capped (0.8; 0.5 when speculative). Review by the owner does not raise either.
  * New insights are CANDIDATES. Only the owner's PIN keeps (or rejects) one. A rejected insight is never re-proposed. Nothing changes any behaviour: an insight is a note, not a rule.
  * No private text: anything that looks like the loved one's school work, contact details, a secret, a path or a PIN is refused. Insights carry counts and names of Echo's own parts, never conversation text.
  * Owner: Echo's own (`echo`, visible to both) unless a cited task belongs to one person; then it belongs to that person (restricted like any of their data); a mixture is `unknown` (visible to nobody).
  * Consolidation (no model): near-duplicates merge (supports counted, evidence united); insights about the same subject with opposite polarity are flagged as contradicting each other, never resolved
    silently; unreviewed candidates expire after 30 days; an insight whose cited findings no longer hold goes stale (kept) or expires (candidate).
Retention: candidates and stale insights are `short_lived`; kept ones are `reviewable`."""
from __future__ import annotations

import hashlib
import json
import re
import time

from core import privacy

from .. import audit, gate, pin, store
from ..social import guard
from . import feedback, tasks

KINDS = ("reasoning", "scheduling", "knowledge", "process")
ACTIVE = ("candidate", "kept", "stale")
EVIDENCE_KINDS = ("finding", "task", "reasoning", "proposal", "window")
TEXT_MAX, EVIDENCE_MAX, EXPIRE_DAYS, DUP_JACCARD = 300, 8, 30, 0.8
CONF_CAP, CONF_CAP_SPECULATIVE = 0.8, 0.5
WINDOW_MIN_N = 5
TOK = re.compile(r"[a-z0-9]{3,}")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orch_reflect (id INTEGER PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL, polarity INTEGER NOT NULL DEFAULT 0,
  text TEXT NOT NULL, evidence TEXT NOT NULL, claim_class TEXT NOT NULL, confidence REAL NOT NULL, status TEXT NOT NULL DEFAULT 'candidate', supports INTEGER NOT NULL DEFAULT 1,
  owner TEXT NOT NULL DEFAULT 'echo', contradicts TEXT NOT NULL DEFAULT '[]', fingerprint TEXT NOT NULL UNIQUE, reviewed REAL, reviewed_by TEXT, merged_into INTEGER);
CREATE INDEX IF NOT EXISTS orch_reflect_status ON orch_reflect(status);
"""


def _conn():
    c = feedback._conn()                      # also makes the task, reasoning-log, workspace and feedback tables
    c.executescript(_SCHEMA)
    return c


def _toks(s: str) -> frozenset:
    return frozenset(TOK.findall((s or "").lower()))


def _jac(a: str, b: str) -> float:
    x, y = _toks(a), _toks(b)
    return len(x & y) / len(x | y) if x | y else 0.0


def _evidence(c, raw) -> tuple[list[dict], str | None]:
    """Normalise and CHECK the cited evidence. Returns (list, None) or ([], why-refused)."""
    if not isinstance(raw, (list, tuple)) or not raw:
        return [], "an insight must cite evidence"
    out, seen = [], set()
    for e in list(raw)[:EVIDENCE_MAX]:
        if not isinstance(e, dict) or e.get("kind") not in EVIDENCE_KINDS:
            return [], f"unknown evidence kind (allowed: {', '.join(EVIDENCE_KINDS)})"
        k = e["kind"]
        if k == "window":
            n, days = e.get("n"), e.get("days")
            if not isinstance(n, int) or n < WINDOW_MIN_N or not isinstance(days, (int, float)):
                return [], f"an aggregate window needs n >= {WINDOW_MIN_N} samples and a number of days"
            item = {"kind": "window", "n": n, "days": days, "what": str(e.get("what", ""))[:40]}
        else:
            i = e.get("id")
            table = {"finding": "orch_feedback", "task": "orch_tasks", "reasoning": "orch_reason_log", "proposal": "proposals"}[k]
            if not isinstance(i, int) or c.execute(f"SELECT 1 FROM {table} WHERE id=?", (i,)).fetchone() is None:
                return [], f"cited {k} {i!r} does not exist"
            item = {"kind": k, "id": i}
        key = json.dumps(item, sort_keys=True)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out, None


def _claim(evidence: list[dict]) -> str:
    strong = any(e["kind"] in ("finding", "window") for e in evidence) or len(evidence) >= 2
    return "inferred" if strong else "speculative"


def _confidence(evidence: list[dict], claim: str, given) -> float:
    base = 0.3 + 0.1 * len(evidence) + (0.1 if any(e["kind"] in ("finding", "window") for e in evidence) else 0.0)
    cap = CONF_CAP if claim == "inferred" else CONF_CAP_SPECULATIVE
    try:
        c = min(base, float(given)) if given is not None else base
    except (TypeError, ValueError):
        c = base
    return round(max(0.0, min(c, cap)), 2)


def _owner(c, evidence: list[dict]) -> str:
    people = set()
    for e in evidence:
        if e["kind"] == "task":
            r = c.execute("SELECT person FROM orch_tasks WHERE id=?", (e["id"],)).fetchone()
            if r and r["person"]:
                people.add(r["person"])
    if not people:
        return "echo"
    return next(iter(people)) if len(people) == 1 else "unknown"


def add(kind: str, subject: str, text: str, evidence, polarity: int = 0, confidence=None, by: str = "echo") -> dict:
    """Propose an insight (a CANDIDATE). Refused, with the reason, if it breaks any rule above."""
    if not gate.allowed():
        return {"ok": False, "why": "Echo Evolve is closed; no new insights"}
    if kind not in KINDS:
        return {"ok": False, "why": f"kind must be one of {', '.join(KINDS)}"}
    subject, text = (subject or "").strip()[:60], re.sub(r"\s+", " ", (text or "").strip())
    if not subject or not text or len(text) > TEXT_MAX:
        return {"ok": False, "why": f"an insight needs a subject and text of at most {TEXT_MAX} characters"}
    if polarity not in (-1, 0, 1):
        return {"ok": False, "why": "polarity is -1, 0 or +1"}
    if privacy.is_private(text):
        return {"ok": False, "why": "looks like the loved one's school work: never recorded here"}
    ok, why = guard.outbound(text, max_len=10**6)
    if not ok:
        return {"ok": False, "why": "refused: " + "; ".join(why)}
    with _conn() as c:
        ev, bad = _evidence(c, evidence)
        if bad:
            return {"ok": False, "why": bad}
        claim, owner = _claim(ev), _owner(c, ev)
        fp = hashlib.sha256(f"{kind}|{subject}|{polarity}|{' '.join(sorted(_toks(text)))}".encode()).hexdigest()[:24]
        old = c.execute("SELECT id, status, evidence, supports FROM orch_reflect WHERE fingerprint=?", (fp,)).fetchone()
        now = time.time()
        if old:
            if old["status"] == "rejected":
                return {"ok": False, "why": "the owner rejected this insight; it is not proposed again"}
            merged = {json.dumps(e, sort_keys=True): e for e in json.loads(old["evidence"]) + ev}
            c.execute("UPDATE orch_reflect SET evidence=?, supports=supports+1, updated=? WHERE id=?", (json.dumps(list(merged.values())[:EVIDENCE_MAX]), now, old["id"]))
            return {"ok": True, "id": old["id"], "duplicate": True, "status": old["status"]}
        rid = c.execute("INSERT INTO orch_reflect (created, updated, kind, subject, polarity, text, evidence, claim_class, confidence, owner, fingerprint) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (now, now, kind, subject, polarity, text, json.dumps(ev), claim, _confidence(ev, claim, confidence), owner, fp)).lastrowid
    audit.log("reflect.proposed", actor=(by or "echo")[:40], insight=rid, kind=kind, owner=owner)
    return {"ok": True, "id": rid, "status": "candidate", "claim_class": claim, "owner": owner}


def get(insight_id: int) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM orch_reflect WHERE id=?", (insight_id,)).fetchone()
    return _row(r)


def _row(r) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    d["evidence"], d["contradicts"] = json.loads(d["evidence"]), json.loads(d["contradicts"])
    return d


def list_(status: str | None = None, limit: int = 50) -> list[dict]:
    q, a = "SELECT * FROM orch_reflect", []
    if status:
        q += " WHERE status=?"
        a.append(status)
    with _conn() as c:
        return [_row(r) for r in c.execute(q + " ORDER BY id DESC LIMIT ?", (*a, limit))]


def stats() -> dict:
    with _conn() as c:
        by = {r[0]: r[1] for r in c.execute("SELECT status, COUNT(*) FROM orch_reflect GROUP BY status")}
        contra = c.execute("SELECT COUNT(*) FROM orch_reflect WHERE status IN ('candidate','kept') AND contradicts<>'[]'").fetchone()[0]
    return {"by_status": by, "contradictions": contra, "active": sum(by.get(s, 0) for s in ACTIVE)}


# ---------- generate candidates from the feedback loop (no model) ----------
def _pct(x) -> str:
    return f"{round(100 * x)}%" if isinstance(x, (int, float)) else "?"


TEMPLATES = {
    "failing_kind": lambda f: ("process", f"task:{f['subject']}", -1, f"{f['subject']} tasks fail or time out in {_pct(f['metric'].get('fail_share'))} of {f['metric'].get('n', '?')} runs."),
    "timeouts": lambda f: ("process", f"task:{f['subject']}", -1, f"{f['metric'].get('timed_out', '?')} of {f['metric'].get('n', '?')} {f['subject']} runs hit their timeout."),
    "slow_kind": lambda f: ("process", f"task:{f['subject']}", -1, f"{f['subject']} takes about {f['metric'].get('median_actual_s', '?')} s against an expected {f['metric'].get('median_expected_s', '?')} s: the estimate is off or something is slow."),
    "yield_pressure": lambda f: ("scheduling", f"yield:{f['subject']}", -1, f"{f['subject']} tasks keep giving way to the conversation ({f['metric'].get('yields', '?')} yields)."),
    "starved_queue": lambda f: ("scheduling", "queue", -1, f"{f['metric'].get('waiting', '?')} queued tasks have waited more than a day."),
    "deliberation_unresolved": lambda f: ("reasoning", "system2", -1, f"Deliberate reasoning left {_pct(f['metric'].get('s2_needs_review_share'))} of {f['metric'].get('system2', '?')} answers still needing a person's review."),
    "over_escalation": lambda f: ("reasoning", "system1", -1, f"{_pct(f['metric'].get('escalation_share'))} of {f['metric'].get('answers', '?')} questions escalated beyond the fast pathway."),
    "draft_overturned": lambda f: ("reasoning", "evaluator", -1, f"The reviewer disagreed with {_pct(f['metric'].get('disagree_share'))} of {f['metric'].get('judged', '?')} deliberate drafts."),
    "no_independent_review": lambda f: ("reasoning", "review", -1, f"{_pct(f['metric'].get('not_independent_share'))} of deliberate answers were reviewed by the model that wrote them."),
    "stuck_question": lambda f: ("knowledge", f"question:{f['subject']}", -1, f"A question was asked {f['metric'].get('asked', '?')} times and stayed unresolved {f['metric'].get('unresolved', '?')} times: it likely needs new information, not more reasoning."),
    "knowledge_gaps": lambda f: ("knowledge", "gaps", -1, f"{f['metric'].get('open_gaps', '?')} questions ended with nothing to answer from."),
}


def from_feedback(days: int = 7) -> dict:
    """Turn the feedback loop's open findings and healthy statistics into CANDIDATE insights. Reads feedback; makes no model call; changes nothing else."""
    rep = feedback.report()
    created, dup, refused = [], 0, []
    for f in rep["findings"]:
        tpl = TEMPLATES.get(f["kind"])
        if not tpl:
            continue
        kind, subject, pol, text = tpl(f)
        r = add(kind, subject, text, [{"kind": "finding", "id": f["id"]}], pol, by="feedback")
        if not r["ok"]:
            refused.append(r["why"])
        elif r.get("duplicate"):
            dup += 1
        else:
            created.append(r["id"])
    rs = rep["reasoning"]
    if rs.get("answers", 0) >= 10 and rs.get("escalation_share") is not None and rs["escalation_share"] <= 0.3:
        r = add("reasoning", "system1", f"{_pct(1 - rs['escalation_share'])} of {rs['answers']} questions were answered by the fast pathway without escalating.", [{"kind": "window", "n": rs["answers"], "days": days, "what": "answers"}], +1, by="feedback")
        if r.get("ok") and not r.get("duplicate"):
            created.append(r["id"])
    if rs.get("system2", 0) >= WINDOW_MIN_N and rs.get("s2_needs_review_share") is not None and rs["s2_needs_review_share"] <= 0.2:
        r = add("reasoning", "system2", f"Deliberate reasoning resolved the uncertainty in {_pct(1 - rs['s2_needs_review_share'])} of {rs['system2']} escalated answers.", [{"kind": "window", "n": rs["system2"], "days": days, "what": "deliberate answers"}], +1, by="feedback")
        if r.get("ok") and not r.get("duplicate"):
            created.append(r["id"])
    return {"created": created, "already_known": dup, "refused": refused[:5]}


# ---------- consolidation (no model) ----------
def consolidate(now: float | None = None, expire_days: int = EXPIRE_DAYS) -> dict:
    now = now or time.time()
    with _conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM orch_reflect WHERE status IN ('candidate','kept','stale') ORDER BY id")]
        finding_state = {r["id"]: r["status"] for r in c.execute("SELECT id, status FROM orch_feedback")}
    merged = expired = stale = 0
    changes: list[tuple] = []                       # (sql, args): applied in ONE write transaction after all reading is done
    alive = {r["id"]: r for r in rows}
    # 1. merge near-duplicates (same kind, subject, polarity)
    for r in rows:
        if r["id"] not in alive:
            continue
        for o in rows:
            if o["id"] <= r["id"] or o["id"] not in alive or (o["kind"], o["subject"], o["polarity"]) != (r["kind"], r["subject"], r["polarity"]):
                continue
            if _jac(r["text"], o["text"]) >= DUP_JACCARD:
                ev = {json.dumps(e, sort_keys=True): e for e in json.loads(r["evidence"]) + json.loads(o["evidence"])}
                r["evidence"], r["supports"] = json.dumps(list(ev.values())[:EVIDENCE_MAX]), r["supports"] + o["supports"]
                changes.append(("UPDATE orch_reflect SET status='merged', merged_into=?, updated=? WHERE id=?", (r["id"], now, o["id"])))
                changes.append(("UPDATE orch_reflect SET evidence=?, supports=?, updated=? WHERE id=?", (r["evidence"], r["supports"], now, r["id"])))
                del alive[o["id"]]
                merged += 1
    # 2. expire unreviewed candidates; stale-ify insights whose cited findings no longer hold
    for r in list(alive.values()):
        findings = [e["id"] for e in json.loads(r["evidence"]) if e["kind"] == "finding"]
        if r["status"] == "candidate" and now - r["created"] > expire_days * 86400:
            changes.append(("UPDATE orch_reflect SET status='expired', updated=? WHERE id=?", (now, r["id"])))
            del alive[r["id"]]
            expired += 1
        elif findings and all(finding_state.get(i) not in ("open", "proposed") for i in findings):
            new = "stale" if r["status"] == "kept" else ("expired" if r["status"] == "candidate" else None)
            if new and new != r["status"]:
                changes.append(("UPDATE orch_reflect SET status=?, updated=? WHERE id=?", (new, now, r["id"])))
                if new == "expired":
                    del alive[r["id"]]
                    expired += 1
                else:
                    r["status"] = new
                    stale += 1
    # 3. contradictions among what is still active (candidate/kept): same subject, opposite polarity
    flags = {i: [] for i in alive}
    pairs = 0
    for a in alive.values():
        for b in alive.values():
            if a["id"] < b["id"] and a["subject"] == b["subject"] and a["polarity"] * b["polarity"] == -1 and a["status"] != "stale" and b["status"] != "stale":
                flags[a["id"]].append(b["id"])
                flags[b["id"]].append(a["id"])
                pairs += 1
    for i, others in flags.items():
        changes.append(("UPDATE orch_reflect SET contradicts=? WHERE id=?", (json.dumps(sorted(others)), i)))
    with _conn() as c:
        for sql, args in changes:
            c.execute(sql, args)
    return {"merged": merged, "expired": expired, "stale": stale, "contradictions": pairs}


# ---------- review (PIN) ----------
def review(insight_id: int, keep: bool, pin_code: str, by: str = "owner") -> dict:
    """the owner keeps or rejects a candidate (or re-keeps a stale one). Needs the PIN. Keeping changes neither the claim class nor the confidence."""
    if not pin.verify(pin_code):
        return {"ok": False, "why": "pin refused" + (f" (locked for {pin.locked_for()} s)" if pin.locked_for() else "")}
    with _conn() as c:
        r = c.execute("SELECT status FROM orch_reflect WHERE id=?", (insight_id,)).fetchone()
        if not r:
            return {"ok": False, "why": "no such insight"}
        if r["status"] not in ("candidate", "stale"):
            return {"ok": False, "why": f"already {r['status']}"}
        st = "kept" if keep else "rejected"
        c.execute("UPDATE orch_reflect SET status=?, reviewed=?, reviewed_by=?, updated=? WHERE id=?", (st, time.time(), by[:40], time.time(), insight_id))
    audit.log("reflect." + st, actor=by, insight=insight_id)
    return {"ok": True, "id": insight_id, "status": st}


# ---------- the unified memory view reads these ----------
def unified_records() -> list[dict]:
    from .. import ownership
    out = []
    try:
        rows = list_(None, 500)
    except Exception:  # noqa: BLE001
        return []
    for r in rows:
        if r["status"] not in ACTIVE:
            continue
        aud = list(ownership.AUDIENCE[r["owner"]])
        rid = f"reflect:{r['id']}"
        out.append({"rid": rid, "kind": "reflective", "label": f"insight #{r['id']} ({r['kind']}: {r['subject']})", "owner": r["owner"], "audience": aud,
                    "owner_reason": "Echo's own note about his work" if r["owner"] == "echo" else "cites tasks that belong to one person",
                    "claim_class": r["claim_class"], "stored_status": r["status"], "provenance": {"source": "orchestrator.reflect", "told_by": None, "span": None}, "created": r["created"],
                    "confidence": r["confidence"], "retrieved": None, "last_used": None, "retention": "reviewable" if r["status"] == "kept" else "short_lived", "mentions_loved_one": False,
                    "_id": r["id"], "_cls": {"id": rid, "owner": r["owner"], "audience": aud}})
    return out


def text_of(insight_id: int) -> str | None:
    r = get(insight_id)
    return r["text"] if r else None


def _handler(ctx) -> dict:
    g = from_feedback()
    c = consolidate()
    return {"ok": True, "created": len(g["created"]), "already_known": g["already_known"], **c}


tasks.register(tasks.Handler("reflect_review", _handler, priority=2, needs_model=False, timeout_s=60, expected_s=2, doc="Turns the feedback loop into candidate insights and consolidates them; changes nothing else."))
