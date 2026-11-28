"""Retention DRY RUN (Directive Stage 3, step 3.7). Shows what a retention policy WOULD do; there is no apply function: nothing is archived, hidden, down-ranked or deleted, here or anywhere.
Echo's memory is never deleted. If the owner ever approves a policy, "archive" means the existing reversible hide (memory/store.py forget -> restorable, versions kept), done by Echo's own store.

Classes (evolve/unified.py): permanent items are never candidates. Only `reviewable` memories (the owner, 2026-11-17: this includes the automatic conversation summaries, photo captions, learned
documents and accepted research) can be. A reviewable memory is a CANDIDATE only if ALL hold: older than min_age_days, not retrieved in the last unused_days (or never), and its importance
score is below max_priority (default: Echo's own 25th percentile). Everything else is PROTECTED and the report says why. Items the viewer may not see are counted, never listed."""
from __future__ import annotations

import time

from . import ownership, ro, unified

POLICY = {"min_age_days": 90, "unused_days": 60, "max_priority": None}       # None = Echo's own 25th percentile of importance scores
SENSITIVITY_AGES = (7, 14, 30, 60, 90)
LIST_CAP = 20


def _facts(db_path):
    db = ro.open_ro(db_path or ro.default_path())
    try:
        try:
            pr = {r["item_id"]: r["score"] for r in db.execute("SELECT item_id, score FROM priority WHERE item_type='memory'")}
        except Exception:  # noqa: BLE001
            pr = {}
        return pr
    finally:
        db.close()


def _percentile(xs: list[float], q: float) -> float | None:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))] if xs else None


def _why_protected(r: dict, pol: dict, now: float, prio: dict) -> str | None:
    """None = a candidate; otherwise the first reason it is protected."""
    age = (now - (r["created"] or now)) / 86400
    if age < pol["min_age_days"]:
        return "too young"
    last = r["last_used"]
    if last and (now - last) / 86400 < pol["unused_days"]:
        return "used recently"
    score = prio.get(r["_id"])
    if score is not None and pol["max_priority"] is not None and score >= pol["max_priority"]:
        return "important to Echo"
    return None


def dry_run(viewer: str | None = "owner", policy: dict | None = None, now: float | None = None, db_path=None, rules=None) -> dict:
    now = now or time.time()
    rules = unified.resolve_rules(rules)
    pol = {**POLICY, **(policy or {})}
    prio = _facts(db_path)
    if pol["max_priority"] is None:
        pol["max_priority"] = _percentile(list(prio.values()), 0.25)
    recs = [r for r in unified.build(db_path, ("episodic", "semantic", "procedural")) if r["rid"].startswith("memory:")]
    classes = {c: 0 for c in unified.RETENTION}
    for r in recs:
        classes[r["retention"]] += 1
    review = [r for r in recs if r["retention"] == "reviewable"]
    seen = [r for r in review if ownership.visible(r["_cls"], viewer, rules)[0]]
    withheld = len(review) - len(seen)

    def run(p: dict) -> tuple[list, dict]:
        cands, prot = [], {}
        for r in seen:
            why = _why_protected(r, p, now, prio)
            if why is None:
                cands.append(r)
            else:
                prot[why] = prot.get(why, 0) + 1
        return cands, prot

    cands, protected = run(pol)
    by_source: dict = {}
    for r in cands:
        k = (r["provenance"]["source"] or "?").split(":")[0] + ":" + ((r["provenance"]["source"] or "").split(":")[1][:20] if ":" in (r["provenance"]["source"] or "") else "")
        by_source[k] = by_source.get(k, 0) + 1
    sens = [{"min_age_days": a, "candidates": len(run({**pol, "min_age_days": a})[0])} for a in SENSITIVITY_AGES]
    ages = [(now - (r["created"] or now)) / 86400 for r in seen]
    oldest = max(ages) if ages else 0
    earliest = None if (cands or not ages) else round(max(0.0, pol["min_age_days"] - oldest), 1)
    return {"applies": False, "viewer": viewer, "policy": {**pol, "max_priority": None if pol["max_priority"] is None else round(pol["max_priority"], 3)}, "classes": classes,
            "reviewable": {"total": len(review), "listed_for_viewer": len(seen), "withheld": withheld},
            "candidates": {"count": len(cands), "by_source": by_source, "sample": [r["rid"] for r in cands[:LIST_CAP]]}, "protected_because": protected, "sensitivity": sens,
            "oldest_reviewable_days": round(oldest, 1), "days_until_anything_could_qualify": earliest,
            "action": "none applied. If approved later, 'archive' = the existing reversible hide; nothing is deleted and the versions table keeps every change."}
