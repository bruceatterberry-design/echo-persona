"""Unified memory view (Directive Stage 3, step 3.1): ONE record shape over Echo's memory kinds, read-only, built on what already exists (nothing is copied or replaced).

Kinds: episodic (conversation episodes + their summary notes), semantic (memories, learned notes, and the facts read from them), procedural (the owner-approved reply rules, learned patterns),
working (the live snapshot: see evolve/working.py, not listed here), reflective (Echo Evolve's own insights about his reasoning and work: evolve/orchestrator/reflect.py, step 3.4).
Every record carries: owner and audience (evolve/ownership.py), claim class (evolve/graph.py incl. the owner's fact-trust rule), provenance, created, last use, retention class.
RECORDS CARRY NO TEXT, only ids and labels; `text()` fetches one item's words and only if the viewer may see it. Items the viewer may not see are COUNTED, never listed.
Viewer: 'owner' | 'loved_one' | None (Echo Evolve's own internal work: only items meant for both people). Unknown owner = visible to nobody unless an approved sharing rule says so.
Retention classes (for the step 3.7 dry run; nothing is deleted or changed here): permanent (a person's own confirmed words, the conversation log, approved reply rules), reviewable
(automatic notes, photo captions, learned documents, accepted research, facts, kept insights), short_lived (Echo Evolve's own unreviewed or stale insights).
the owner's decision 2026-11-17: the automatic conversation summaries are `reviewable`."""
from __future__ import annotations

import json

from core import privacy

from . import graph, ownership, paths, ro

KINDS = ("episodic", "semantic", "procedural", "working", "reflective")
LISTED = ("episodic", "semantic", "procedural", "reflective")           # kinds this view lists; working is a live snapshot (evolve/working.py)
BUILT = {"episodic": True, "semantic": True, "procedural": True, "working": True, "reflective": True}
RETENTION = ("permanent", "reviewable", "short_lived")
PUBLIC_DROP = ("_id", "_cls")


def retention_class(kind: str, status: str | None, source: str | None, told_by: str | None = None) -> str:
    src = source or ""
    if src.startswith(("auto:", "photo:", "learned:", "consolidation:", "evolve:")) or kind in ("summary", "behavior") or status == "learned":
        return "reviewable"
    if status == "confirmed" and (src.startswith(("owner:", "loved_one:")) or (told_by or "").lower() in ("owner", "loved_one")):
        return "permanent"
    return "reviewable"


def _memory_claim(status: str | None, told_by: str | None, source: str | None) -> str:
    if (source or "").startswith("evolve:unverified"):
        return "speculative"                              # accepted research is the owner's decision to keep, not a verified fact
    return graph.memory_trust(status, told_by, source)


def _kind_of(memory_kind: str) -> str:
    return "episodic" if memory_kind == "summary" else "procedural" if memory_kind == "behavior" else "semantic"


def _memories(db) -> list[dict]:
    try:
        use = {r["item_id"]: (r["retrieved"], r["last"]) for r in db.execute("SELECT item_id, retrieved, last FROM usage WHERE item_type='memory'")}
    except Exception:  # noqa: BLE001
        use = {}
    out = []
    for r in db.execute("SELECT id, kind, status, told_by, people, source, content, span, created, confidence FROM memories WHERE coalesce(hidden,0)=0"):
        sp = ownership.speakers_of_span(db, r["span"]) if (r["source"] or "").startswith("auto:conversation-summary") else None
        c = ownership.classify_memory(r, sp)
        u = use.get(r["id"], (0, None))
        out.append({"rid": f"memory:{r['id']}", "kind": _kind_of(r["kind"]), "label": f"{r['kind']} #{r['id']}", "owner": c["owner"], "audience": c["audience"], "owner_reason": c["reasons"][0],
                    "claim_class": _memory_claim(r["status"], r["told_by"], r["source"]), "stored_status": r["status"], "provenance": {"source": r["source"], "told_by": r["told_by"], "span": r["span"]},
                    "created": r["created"], "confidence": r["confidence"], "retrieved": u[0], "last_used": u[1], "retention": retention_class(r["kind"], r["status"], r["source"], r["told_by"]),
                    "mentions_loved_one": c["mentions_loved_one"], "_id": r["id"], "_cls": {"id": f"memory:{r['id']}", "owner": c["owner"], "audience": c["audience"]}})
    return out


def _episodes(db) -> list[dict]:
    try:
        rows = db.execute("SELECT id, start, turns, speakers FROM episodes").fetchall()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for r in rows:
        sp = {s.strip() for s in (r["speakers"] or "").split(",") if s.strip()}
        owner = "owner" if sp == {"owner"} else "loved_one" if sp == {"loved_one"} else "shared" if sp == {"owner", "loved_one"} else "unknown"
        why = {"owner": "only the owner spoke", "loved_one": "only the loved one spoke", "shared": "both were in it"}.get(owner, "speakers not recorded or someone unidentified spoke")
        out.append({"rid": f"episode:{r['id']}", "kind": "episodic", "label": f"episode #{r['id']} ({r['turns']} turns)", "owner": owner, "audience": list(ownership.AUDIENCE[owner]), "owner_reason": why,
                    "claim_class": "inferred", "stored_status": "log", "provenance": {"source": "turns", "told_by": None, "span": None}, "created": r["start"], "confidence": None, "retrieved": None, "last_used": None,
                    "retention": "permanent", "mentions_loved_one": False, "_id": r["id"], "_cls": {"id": f"episode:{r['id']}", "owner": owner, "audience": list(ownership.AUDIENCE[owner])}})
    return out


def _facts(db, g: graph.Graph, owners: dict) -> list[dict]:
    out = []
    for r in db.execute("SELECT id, memory_id, status, source, created, confidence FROM facts WHERE retired IS NULL"):
        base = owners.get(r["memory_id"]) or {"owner": "unknown", "audience": []}       # a fact whose memory is hidden or missing is visible to nobody
        eff, stored = g.claim_of({"id": r["id"], "status": r["status"], "memory_id": r["memory_id"]})
        out.append({"rid": f"fact:{r['id']}", "kind": "semantic", "label": f"fact #{r['id']}", "owner": base["owner"], "audience": base["audience"], "owner_reason": f"inherits from memory #{r['memory_id']}",
                    "claim_class": eff, "stored_status": stored, "provenance": {"source": r["source"], "told_by": None, "span": None}, "created": r["created"], "confidence": r["confidence"], "retrieved": None, "last_used": None,
                    "retention": "reviewable", "mentions_loved_one": False, "_id": r["id"], "_cls": {"id": f"fact:{r['id']}", "owner": base["owner"], "audience": base["audience"]}})
    return out


def _lessons() -> list[dict]:
    try:
        d = json.loads((paths.ROOT / "data" / "lessons.json").read_text())
        items = d.get("lessons", []) if isinstance(d, dict) else d
    except (OSError, ValueError):
        return []
    out = []
    for i, l in enumerate(items):
        if isinstance(l, dict) and l.get("active", True):
            lid = l.get("id", i + 1)
            aud = list(ownership.AUDIENCE["echo"])
            out.append({"rid": f"lesson:{lid}", "kind": "procedural", "label": f"reply rule #{lid}", "owner": "echo", "audience": aud, "owner_reason": "Echo's own reply rule, approved by the owner",
                        "claim_class": "user_provided", "stored_status": "approved", "provenance": {"source": "data/lessons.json", "told_by": "owner", "span": None}, "created": l.get("created"),
                        "confidence": None, "retrieved": None, "last_used": None, "retention": "permanent", "mentions_loved_one": False, "_id": lid, "_cls": {"id": f"lesson:{lid}", "owner": "echo", "audience": aud}})
    return out


def build(db_path=None, kinds=None) -> list[dict]:
    """Every record of the requested kinds (default: all listed kinds), BEFORE any viewer filter. Internal: callers outside this module use view()/counts()/text()."""
    want = set(kinds or LISTED)
    path = db_path or ro.default_path()
    db = ro.open_ro(path)
    g = graph.Graph(path)
    try:
        mem = _memories(db)
        owners = {m["_id"]: m["_cls"] for m in mem}
        recs = [m for m in mem if m["kind"] in want]
        if "episodic" in want:
            recs += _episodes(db)
        if "procedural" in want:
            recs += _lessons()
        if "semantic" in want:
            recs += _facts(db, g, owners)
        if "reflective" in want:
            from .orchestrator import reflect
            recs += reflect.unified_records()
        return recs
    finally:
        g.close()
        db.close()


def resolve_rules(rules):
    """None = use the sharing rules the owner has approved (evolve/sharing.py, fails closed); anything else is taken as given (tests, dry runs)."""
    if rules is not None:
        return rules
    from . import sharing
    return sharing.active_rules()


def _public(r: dict) -> dict:
    return {k: v for k, v in r.items() if k not in PUBLIC_DROP}


def view(viewer: str | None, rules=None, kinds=None, limit: int = 50, offset: int = 0, db_path=None, retention: str | None = None) -> dict:
    """What `viewer` may see, newest first, without text. Withheld items are only counted (by owner), never listed."""
    rules = resolve_rules(rules)
    recs = build(db_path, kinds)
    seen, hidden, by_owner = [], 0, {}
    for r in recs:
        if retention and r["retention"] != retention:
            continue
        ok, _ = ownership.visible(r["_cls"], viewer, rules)
        if ok:
            seen.append(r)
        else:
            hidden += 1
            by_owner[r["owner"]] = by_owner.get(r["owner"], 0) + 1
    seen.sort(key=lambda r: (r["created"] or 0), reverse=True)
    return {"viewer": viewer, "records": [_public(r) for r in seen[offset:offset + limit]], "total_visible": len(seen), "withheld": {"count": hidden, "by_owner": by_owner},
            "built": dict(BUILT)}


def counts(viewer: str | None = None, rules=None, db_path=None) -> dict:
    """The whole picture in numbers, for the dashboard: per kind, owner, claim class and retention class; visible vs withheld for `viewer`."""
    rules = resolve_rules(rules)
    recs = build(db_path)
    out: dict = {"viewer": viewer, "total": len(recs), "built": dict(BUILT), "by_kind": {}, "by_owner": {}, "by_claim_class": {}, "by_retention": {}, "visible": 0, "withheld": 0}
    for r in recs:
        for key, val in (("by_kind", r["kind"]), ("by_owner", r["owner"]), ("by_claim_class", r["claim_class"]), ("by_retention", r["retention"])):
            out[key][val] = out[key].get(val, 0) + 1
        out["visible" if ownership.visible(r["_cls"], viewer, rules)[0] else "withheld"] += 1
    return out


def text(rid: str, viewer: str | None, rules=None, db_path=None) -> dict:
    """The words of ONE item, only if `viewer` may see it. Conversation episodes are not served as text here."""
    rules = resolve_rules(rules)
    recs = {r["rid"]: r for r in build(db_path)}
    r = recs.get(rid)
    if r is None:
        return {"ok": False, "why": "no such item (or it is hidden)"}
    ok, why = ownership.visible(r["_cls"], viewer, rules)
    if not ok:
        return {"ok": False, "why": why}
    kind, _, num = rid.partition(":")
    db = ro.open_ro(db_path or ro.default_path())
    try:
        if kind == "memory":
            row = db.execute("SELECT content FROM memories WHERE id=?", (int(num),)).fetchone()
            body = row["content"] if row else None
        elif kind == "fact":
            row = db.execute("SELECT s.name sn, f.predicate p, o.name onm, f.value v FROM facts f JOIN entities s ON s.id=f.subject_id LEFT JOIN entities o ON o.id=f.object_id WHERE f.id=?", (int(num),)).fetchone()
            body = f"{row['sn']} {row['p']} {row['onm'] or row['v']}" if row else None
        elif kind == "reflect":
            from .orchestrator import reflect
            body = reflect.text_of(int(num))
        elif kind == "lesson":
            body = next((str(l.get("text", "")) for l in (json.loads((paths.ROOT / "data" / "lessons.json").read_text()).get("lessons", [])) if str(l.get("id")) == num), None)
        else:
            return {"ok": False, "why": "conversation text is not served by the unified view"}
    finally:
        db.close()
    if body is None:
        return {"ok": False, "why": "no text found"}
    if viewer != "loved_one" and privacy.is_private(body):          # second line of defence behind the classifier
        return {"ok": False, "why": "looks like the loved one's school work: only for the loved one"}
    return {"ok": True, "text": body, "owner": r["owner"], "claim_class": r["claim_class"]}
