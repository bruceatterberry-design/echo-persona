"""Data for the dashboard's Memory layer screen (Stage 3). READ-ONLY: counts and labels from the unified memory view, ownership, retention (dry run), redundancy, sharing requests, entity-resolution
candidates, reflective insights and procedural statistics. No memory TEXT and no names of people are included (Echo's own insights are the one exception, shown only when the owner is the owner, Echo or shared, never the loved one's),
the loved one-owned items are only ever counted, and nothing here writes to memory. Decisions (keep an insight, approve a sharing request, approve/roll back a model promotion) go through evolve/decide.py:
Echo's core checks the PIN, the plugin never sees it."""
from __future__ import annotations

import time

VIEWER = "owner"
SHOW_TEXT_OWNERS = ("owner", "echo", "shared")


def _safe(fn, *a, **k):
    try:
        return fn(*a, **k)
    except Exception as e:  # noqa: BLE001
        return {"error": type(e).__name__}


def _ok(d) -> bool:
    return isinstance(d, dict) and "error" not in d


def _dream_insights(db_path=None) -> dict:
    """Phase 6: dream insights waiting for the owner (they have passed Echo's automatic checks) and the ones in use. Read-only view of Echo's memory database;
    deciding goes through evolve/decide.py with the PIN. The text is shown because the owner cannot approve what he cannot read."""
    import sqlite3
    from pathlib import Path
    from memory import insights
    try:
        con = sqlite3.connect(f"file:{db_path or Path(__file__).resolve().parents[1] / 'data' / 'memory.sqlite'}?mode=ro", uri=True, timeout=1)
        try:
            rows = insights.listing(con)
        finally:
            con.close()
    except Exception:  # noqa: BLE001  (a missing table or database means no insights, never a broken screen)
        return {"counts": {}, "waiting": [], "in_use": []}
    counts: dict = {}
    for r in rows:
        counts[r["state"]] = counts.get(r["state"], 0) + 1
    item = lambda r: {"id": r["id"], "text": r["text"][:300], "evidence": len(r["refs"]), "uses": r["uses"], "by": r["approved_by"]}   # noqa: E731
    return {"counts": counts, "waiting": [item(r) for r in rows if r["state"] == "evaluated"][:10], "in_use": [item(r) for r in rows if r["state"] == "approved"][:10]}


def snapshot() -> dict:
    from . import ownership, redundancy, resolution, retention, sharing, unified
    from .orchestrator import procedures, reflect
    out: dict = {"generated": round(time.time())}
    u = _safe(unified.counts, VIEWER)
    out["layers"] = ({k: u.get(k) for k in ("total", "visible", "withheld", "built", "by_kind", "by_owner", "by_claim_class", "by_retention")} if _ok(u) else u)
    o = _safe(ownership.report)
    out["ownership"] = ({"memories": o.get("memories"), "by_owner": o.get("by_owner"), "top_reasons": sorted((o.get("by_reason") or {}).items(), key=lambda kv: -kv[1])[:5]} if _ok(o) else o)
    r = _safe(retention.dry_run, VIEWER)
    out["retention"] = ({"applies": False, "classes": r.get("classes"), "reviewable": r.get("reviewable"), "protected_because": r.get("protected_because"),
                         "days_until_anything_could_qualify": r.get("days_until_anything_could_qualify"), "oldest_reviewable_days": r.get("oldest_reviewable_days"), "policy": r.get("policy")} if _ok(r) else r)
    d = _safe(redundancy.report, VIEWER)
    out["redundancy"] = ({"memories_listed": d.get("memories_listed"), "withheld": d.get("withheld"), "never_retrieved": (d.get("never_retrieved") or {}).get("count"),
                          "never_retrieved_share": (d.get("never_retrieved") or {}).get("share"), "near_duplicates": (d.get("near_duplicates") or {}).get("count"), "note": d.get("note")} if _ok(d) else d)
    rules = _safe(sharing.active_rules)
    pend = _safe(sharing.list_, "pending")
    out["sharing"] = {"active_rules": len(rules) if isinstance(rules, list) else None,
                      "pending": [{"id": x["id"], "item": x["item_id"], "to": x["to_who"], "reason": (x.get("reason") or "")[:120], "by": x.get("requested_by")} for x in pend[:10]] if isinstance(pend, list) else []}
    e = _safe(resolution.find, VIEWER)
    dec = _safe(resolution.decisions)
    out["entities"] = ({"entities": e.get("entities"), "visible": e.get("visible_entities"), "withheld": e.get("withheld_entities"), "candidates": len(e.get("candidates") or []),
                        "top": [{"title": f"Possible match #{i + 1}", "likelihood": c.get("likelihood"), "reason": c.get("reason"), "proposable": c.get("proposable")}
                                for i, c in enumerate((e.get("candidates") or [])[:5])], "decided": {k: len(v) for k, v in dec.items()} if isinstance(dec, dict) and "error" not in dec else None} if _ok(e) else e)
    st = _safe(reflect.stats)
    cand = _safe(reflect.list_, None, 60)
    shown, hidden = [], 0
    for x in (cand if isinstance(cand, list) else []):
        if x["status"] not in ("candidate", "stale"):
            continue
        if x.get("owner") in SHOW_TEXT_OWNERS:
            shown.append({"id": x["id"], "kind": x["kind"], "subject": x["subject"], "text": x["text"][:240], "confidence": x["confidence"], "claim_class": x["claim_class"],
                          "status": x["status"], "evidence": len(x.get("evidence") or [])})
        else:
            hidden += 1
    out["reflective"] = {"stats": st if _ok(st) else None, "pending": shown[:10], "pending_hidden": hidden}
    out["dream_insights"] = _dream_insights()
    p = _safe(procedures.report, VIEWER)
    n = lambda v: len(v) if isinstance(v, (list, dict)) else v          # noqa: E731  (counts only: the lists hold names of code paths and rules)
    out["procedural"] = ({"turns": p.get("turns"), "withheld_turns": p.get("withheld_turns"), "conversation": n(p.get("conversation")), "tasks": n(p.get("tasks")), "rules": n(p.get("rules")),
                          "trends": n(p.get("trends")), "not_enough_runs": n(p.get("not_enough_runs")), "note": p.get("note")} if _ok(p) else p)
    return out
