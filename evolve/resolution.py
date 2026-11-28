"""Entity-resolution CANDIDATES (Directive Stage 3, step 3.8): possible duplicates in Echo's knowledge graph, offered to the owner as PIN-gated proposals. NOTHING IS MERGED, here or anywhere:
approving a proposal records the owner's decision only (see evolve/proposals.py); the merge itself would be a separate, later step done by Echo's own store with the versions table keeping every change.
Read-only on Echo's memory (mode=ro). Proposals go in Echo Evolve's own database.

How a pair is found (same type unless noted), with a heuristic likelihood, NOT a probability:
  punctuation_variant  equal after dropping case, accents, 's, a leading the/a/an and punctuation                     0.85
  alias_overlap        one entity's name or alias is another's, same type                                            0.70
  typo                 names differ by one character (both at least 5 letters)                                       0.50
  first_name           a person's single-word name is the first word of another person's longer name                0.55
  name_extension       one name's words are all inside the other's (place, thing, event ...)                         0.35
  same_name_other_type identical names but different types ("Pat" the person, "Pat's" the place)                  0.20
Evidence then moves it: mentioned together in a memory (they are probably different things) x0.6; the same fact on both (+0.10, at most 0.95); a CONFLICT in a one-answer fact such as lives_in,
works_at or married_to (x0.3 and flagged `likely different`). Only pairs of 0.50 or more with no conflict are PROPOSED, at most 5 per run; reported-only pairs stay in the candidate list.
Privacy: an entity is shown to a viewer only if it is not the loved one's school work (core/privacy) and at least one memory that mentions it is visible to that viewer (evolve/ownership.py with the approved
sharing rules); entities with no mentions are shown. Withheld entities are counted, never listed. A pair already decided (approved = same, rejected = different) is never proposed again."""
from __future__ import annotations

import re
import unicodedata

from core import privacy

from . import audit, gate, graph, ownership, proposals, ro, store

MIN_PROPOSE = 0.50
MAX_NEW = 5
BASE = {"punctuation_variant": 0.85, "alias_overlap": 0.70, "first_name": 0.55, "typo": 0.50, "name_extension": 0.35, "same_name_other_type": 0.20}
ARTICLES = {"the", "a", "an"}
INDEFINITE = re.compile(r"^\s*(a|an)\s+\S", re.I)


def norm_name(s: str | None) -> str:
    t = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"['’]s\b", "", t)
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    words = [w for w in t.split() if w]
    if len(words) > 1 and words[0] in ARTICLES:
        words = words[1:]
    return " ".join(words)


def _edit1(a: str, b: str) -> bool:
    """True if a and b differ by exactly one insertion, deletion or substitution."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    s, l = (a, b) if len(a) < len(b) else (b, a)
    i = 0
    while i < len(s) and s[i] == l[i]:
        i += 1
    return s[i:] == l[i + 1:]


def _load(db) -> tuple[list[dict], dict, dict, dict, dict]:
    ents = [dict(r) for r in db.execute("SELECT id, type, name FROM entities")]
    names: dict[int, set] = {e["id"]: {norm_name(e["name"])} for e in ents}
    for r in db.execute("SELECT entity_id, alias FROM aliases"):
        if r["entity_id"] in names and norm_name(r["alias"]):
            names[r["entity_id"]].add(norm_name(r["alias"]))
    mentions: dict[int, set] = {}
    for r in db.execute("SELECT a_id, b_id FROM relations WHERE a_type='memory' AND rel='mentions' AND b_type='entity'"):
        mentions.setdefault(r["b_id"], set()).add(r["a_id"])
    facts: dict[int, set] = {}
    single: dict[int, dict] = {}
    for r in db.execute("SELECT subject_id, predicate, object_id, value FROM facts WHERE retired IS NULL"):
        val = ("e", r["object_id"]) if r["object_id"] else ("v", norm_name(r["value"]))
        facts.setdefault(r["subject_id"], set()).add((r["predicate"], val))
        if r["predicate"] in graph.SINGLE:
            single.setdefault(r["subject_id"], {}).setdefault(r["predicate"], set()).add(val)
    return ents, names, mentions, facts, single


def _visible_entities(db, ents, mentions, viewer, rules) -> tuple[set, int]:
    """Entities the viewer may see: not school work by name, and (if mentioned at all) mentioned in at least one memory the viewer may see."""
    ok_mem = {c["id"].split(":")[-1]: ownership.visible(c, viewer, rules)[0] for c in ownership.classify_all(db)}
    seen, hidden = set(), 0
    for e in ents:
        ms = mentions.get(e["id"], set())
        if privacy.is_private(e["name"]) or (ms and not any(ok_mem.get(str(m), False) for m in ms)):
            hidden += 1
        else:
            seen.add(e["id"])
    return seen, hidden


def find(viewer: str | None = "owner", db_path=None, rules=None) -> dict:
    """All candidate pairs this viewer may see, best first. Read-only."""
    from . import unified
    rules = unified.resolve_rules(rules)
    db = ro.open_ro(db_path or ro.default_path())
    try:
        ents, names, mentions, facts, single = _load(db)
        visible, hidden = _visible_entities(db, ents, mentions, viewer, rules)
    finally:
        db.close()
    by_id = {e["id"]: e for e in ents}
    vis = [e for e in ents if e["id"] in visible]
    out = []
    for i, a in enumerate(vis):
        for b in vis[i + 1:]:
            r = _classify(a, b, names)
            if r is None:
                continue
            reason, score = r
            ma, mb = mentions.get(a["id"], set()), mentions.get(b["id"], set())
            co = len(ma & mb)
            shared = len(facts.get(a["id"], set()) & facts.get(b["id"], set()))
            conflict = any(p in single.get(b["id"], {}) and single[a["id"]][p].isdisjoint(single[b["id"]][p]) for p in single.get(a["id"], {}))
            flags = []
            if co:
                score *= 0.6
                flags.append("mentioned together in a memory")
            if shared:
                score = min(0.95, score + 0.10)
            if INDEFINITE.match(a["name"] or "") or INDEFINITE.match(b["name"] or ""):
                score *= 0.5                                                  # "a man" describes an unspecified thing; it is not a specific entity worth merging
                flags.append("generic description (starts with a/an)")
            if conflict:
                score *= 0.3
                flags.append("likely different: they disagree on a one-answer fact")
            out.append({"a": {k: a[k] for k in ("id", "type", "name")}, "b": {k: b[k] for k in ("id", "type", "name")}, "reason": reason, "likelihood": round(score, 2),
                        "evidence": {"mentioned_together": co, "shared_facts": shared, "conflict": conflict}, "flags": flags, "proposable": score >= MIN_PROPOSE and not conflict})
    # a short name that fits SEVERAL longer ones ("robert" with a brother and Robert Frost) is a partial reference, not a duplicate: say so and lower the score
    shorter_count: dict[int, int] = {}
    for c in out:
        if c["reason"] in ("first_name", "name_extension"):
            sid = _shorter(c)
            shorter_count[sid] = shorter_count.get(sid, 0) + 1
    for c in out:
        if c["reason"] in ("first_name", "name_extension") and shorter_count[_shorter(c)] > 1:
            c["likelihood"] = round(c["likelihood"] * 0.6, 2)
            c["flags"].append(f"ambiguous: the shorter name fits {shorter_count[_shorter(c)]} different entities")
            c["proposable"] = c["likelihood"] >= MIN_PROPOSE and not c["evidence"]["conflict"]
    out.sort(key=lambda c: (-c["likelihood"], c["a"]["id"], c["b"]["id"]))
    return {"viewer": viewer, "entities": len(ents), "visible_entities": len(vis), "withheld_entities": hidden, "candidates": out}


def _shorter(c: dict) -> int:
    """The id of the entity with the shorter name in a candidate pair (ties: a)."""
    return c["a"]["id"] if len(norm_name(c["a"]["name"]).split()) <= len(norm_name(c["b"]["name"]).split()) else c["b"]["id"]


def _classify(a: dict, b: dict, names: dict) -> tuple[str, float] | None:
    na, nb = norm_name(a["name"]), norm_name(b["name"])
    if not na or not nb:
        return None
    if a["type"] != b["type"]:
        return ("same_name_other_type", BASE["same_name_other_type"]) if na == nb else None
    if na == nb:
        return "punctuation_variant", BASE["punctuation_variant"]
    if (names[a["id"]] & names[b["id"]]) - {na, nb} or (nb in names[a["id"]] or na in names[b["id"]]):
        return "alias_overlap", BASE["alias_overlap"]
    wa, wb = na.split(), nb.split()
    if a["type"] == "person" and ((len(wa) == 1 and len(wb) > 1 and wb[0] == wa[0]) or (len(wb) == 1 and len(wa) > 1 and wa[0] == wb[0])):
        return "first_name", BASE["first_name"]
    if len(na) >= 5 and len(nb) >= 5 and _edit1(na, nb):
        return "typo", BASE["typo"]
    if set(wa) < set(wb) or set(wb) < set(wa):
        return "name_extension", BASE["name_extension"]
    return None


def _title(c: dict) -> str:
    return f"Entity resolution: #{c['a']['id']} {c['a']['name']} / #{c['b']['id']} {c['b']['name']}"[:200]


def decisions() -> dict:
    """Pairs the owner has decided: approved = he says they are the same (a later merge step may use this), rejected = different (never proposed again)."""
    out = {"same": [], "different": []}
    with store.conn() as c:
        for r in c.execute("SELECT title, status, decided FROM proposals WHERE title LIKE 'Entity resolution: #%' AND status IN ('approved','rejected')"):
            m = re.match(r"Entity resolution: #(\d+) .* / #(\d+) ", r["title"])
            if m:
                out["same" if r["status"] == "approved" else "different"].append({"a": int(m.group(1)), "b": int(m.group(2)), "decided": r["decided"]})
    return out


def propose(max_new: int = MAX_NEW, db_path=None) -> dict:
    """File PIN-gated proposals for the best candidate pairs, as seen by the owner. Creating a proposal changes nothing. Approving one only records his decision."""
    if not gate.allowed():
        return {"ok": False, "why": "Echo Evolve is closed", "created": []}
    found = find("owner", db_path)
    decided = {(d["a"], d["b"]) for k in decisions().values() for d in k}
    created, skipped = [], []
    for c in found["candidates"]:
        if len(created) >= max_new:
            break
        if not c["proposable"]:
            continue
        key = (c["a"]["id"], c["b"]["id"])
        if key in decided:
            skipped.append({"pair": key, "why": "already decided"})
            continue
        ev = c["evidence"]
        pid = proposals.add({"title": _title(c), "problem": f"These two may be the same {c['a']['type']} ({c['reason'].replace('_', ' ')}, likelihood {c['likelihood']}). Evidence: mentioned together in {ev['mentioned_together']} memories, {ev['shared_facts']} shared facts.",
                             "solution": f"If they are the same, #{c['b']['id']} would be merged into #{c['a']['id']}. NOTHING IS MERGED: approving records that you say they are the same, and rejecting records that they are different (never proposed again). "
                                         "A real merge would be a separate step through Echo's own store, with every change kept in its versions table.",
                             "files": [], "deps": [], "benefits": "Less repetition in what Echo knows about one person or thing, and cleaner relationships.",
                             "risks": "A wrong 'same' decision would later merge two different things. That is why nothing is merged now.", "benchmark": "Heuristic likelihood only; no benchmark.",
                             "rollback": "Nothing to roll back: no memory or entity was changed.", "risk_class": "low"})
        if pid is None:
            skipped.append({"pair": key, "why": "already pending"})
            continue
        created.append({"proposal": pid, "pair": key, "title": _title(c)})
        audit.log("resolution.proposed", proposal=pid, a=c["a"]["id"], b=c["b"]["id"], reason=c["reason"])
    return {"ok": True, "created": created, "skipped": skipped, "candidates_total": len(found["candidates"]), "withheld_entities": found["withheld_entities"]}
