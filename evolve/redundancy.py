"""Redundancy measurement (Directive Stage 3, step 3.9): how much of Echo's memory is never used, how concentrated the retrieval is, and where near-duplicate memories exist.
Read-only; reports only. Feeds the Stage 2 feedback loop and the dashboard. Items the viewer may not see are counted, never listed or compared."""
from __future__ import annotations

import re

from . import ownership, ro, unified

TOK = re.compile(r"[a-z0-9]{3,}")
NEAR_DUP = 0.85
PAIR_CAP = 20
MIN_TOKENS = 4          # tiny texts match by accident


def _tokens(s: str) -> frozenset:
    return frozenset(TOK.findall((s or "").lower()))


def report(viewer: str | None = "owner", db_path=None, rules=None, near_dup: float = NEAR_DUP) -> dict:
    rules = unified.resolve_rules(rules)
    path = db_path or ro.default_path()
    recs = [r for r in unified.build(path, ("episodic", "semantic", "procedural")) if r["rid"].startswith("memory:")]
    seen = [r for r in recs if ownership.visible(r["_cls"], viewer, rules)[0]]
    never = [r for r in seen if not (r["retrieved"] or 0)]
    by_ret, by_kind = {}, {}
    for r in never:
        by_ret[r["retention"]] = by_ret.get(r["retention"], 0) + 1
        by_kind[r["label"].split(" #")[0]] = by_kind.get(r["label"].split(" #")[0], 0) + 1
    counts = sorted((r["retrieved"] or 0 for r in seen), reverse=True)
    total = sum(counts)
    top10 = sum(counts[:10])
    used = [c for c in counts if c > 0]
    # near duplicates: same kind, same visibility, token overlap
    db = ro.open_ro(path)
    try:
        text = {r["rid"]: _tokens(row["content"]) for r in seen for row in [db.execute("SELECT content FROM memories WHERE id=?", (r["_id"],)).fetchone()] if row}
    finally:
        db.close()
    pairs, by_label = [], {}
    for r in seen:
        by_label.setdefault(r["label"].split(" #")[0], []).append(r["rid"])
    for rids in by_label.values():
        for i, a in enumerate(rids):
            ta = text.get(a, frozenset())
            if len(ta) < MIN_TOKENS:
                continue
            for b in rids[i + 1:]:
                tb = text.get(b, frozenset())
                if len(tb) < MIN_TOKENS:
                    continue
                j = len(ta & tb) / len(ta | tb)
                if j >= near_dup:
                    pairs.append((a, b, round(j, 3)))
    pairs.sort(key=lambda p: -p[2])
    return {"viewer": viewer, "memories_listed": len(seen), "withheld": len(recs) - len(seen),
            "never_retrieved": {"count": len(never), "share": round(len(never) / len(seen), 3) if seen else None, "by_retention": by_ret, "by_kind": by_kind},
            "retrieval": {"total": total, "memories_ever_retrieved": len(used), "top10_share": round(top10 / total, 3) if total else None,
                          "median_when_used": sorted(used)[len(used) // 2] if used else None},
            "near_duplicates": {"threshold": near_dup, "count": len(pairs), "pairs": pairs[:PAIR_CAP]},
            "note": "Reports only. A never-retrieved memory is not a useless one: recordings the owner made are kept whether or not they were ever asked about."}
