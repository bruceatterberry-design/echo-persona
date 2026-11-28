"""Who does a memory belong to, and who may see it? (Directive Stage 3, step 3.2; the owner's decisions 2026-11-17: the loved one's school items stay the loved one-only; a memory of the owner's that
mentions the loved one is the owner's.) DERIVED on read from signals already in the memory (who told it, where it came from, who spoke in the conversation it summarises, whether it looks like
the loved one's school work). Nothing is written, to memory.sqlite or anywhere else: changing a rule here changes no stored data.

Owners: owner | loved_one | shared | echo | unknown.   Audience (who may see it): owner -> the owner; loved_one -> the loved one; shared -> both; echo -> both (Echo's own non-personal notes); unknown -> NOBODY.
UNKNOWN IS THE MOST RESTRICTED, NEVER GUESSED: if no rule below recognises where a memory came from, it is visible to no one until the owner approves a sharing rule for it.
Precedence (first match wins, most restrictive first):
  1. looks like the loved one's school work (core/privacy keyword net)        -> loved_one
  2. told by the loved one / source loved_one:                                     -> loved_one
  3. told by the owner / source owner: / accepted research (evolve:unverified, approved with the PIN) -> owner      (may mention the loved one: flagged, still the owner's)
  4. conversation summary: owner from who spoke in its turns (owner only -> owner; loved_one only -> loved_one; both -> shared; anyone unidentified or none -> unknown).
     OPT-IN narrowing (data/evolve/ownership_rules.json {"unidentified_without_loved_one_is_owner": true}, the owner 2026-11-18): when nobody was identified as the loved one and the summary's own
     text never mentions the loved one, her, she or his wife, the conversation is the owner's (his view only). A summary that mentions her stays unknown (about 44 of 125 on 2026-11-18).
  5. everything else (learned documents, patterns, consolidation notes, anything new)  -> unknown
It is a heuristic, not proof of ownership: the keyword net has blind spots (see core/privacy.py) and an unidentified speaker is never assumed to be the owner."""
from __future__ import annotations

import re

from core import privacy

from . import paths, ro

OWNERS = ("owner", "loved_one", "shared", "echo", "unknown")
AUDIENCE = {"owner": ("owner",), "loved_one": ("loved_one",), "shared": ("owner", "loved_one"), "echo": ("owner", "loved_one"), "unknown": ()}
MENTIONS_LOVED_ONE = re.compile(r"\blori\b", re.I)
POINTS_TO_LOVED_ONE = re.compile(r"\b(?:loved_one|laurie|laura|she|her|hers|wife|mrs\.?)\b", re.I)      # any sign a summary is about her or her talking
RULES = lambda: paths.DATA / "ownership_rules.json"                                              # noqa: E731  (data/evolve, NOT the guarded protected/ folder)
SPAN = re.compile(r"^turns:(\d+)-(\d+)$")


def speakers_of_span(db, span: str | None) -> set[str] | None:
    """Who spoke (user turns only) in 'turns:a-b'. None if the span is missing or malformed. An unrecorded speaker shows up as 'unknown'."""
    m = SPAN.match(span or "")
    if not m:
        return None
    rows = db.execute("SELECT speaker FROM turns WHERE id BETWEEN ? AND ? AND role='user'", (int(m.group(1)), int(m.group(2)))).fetchall()
    return {(r[0] or "unknown") for r in rows}


def _unidentified_is_owner() -> bool:
    """Is the opt-in narrowing switched on? Off unless the rules file says true (a missing or unreadable file means off)."""
    try:
        import json
        return json.loads(RULES().read_text()).get("unidentified_without_loved_one_is_owner") is True
    except (OSError, ValueError, AttributeError):
        return False


def classify_memory(row, speakers: set[str] | None = None) -> dict:
    """row: anything with id, kind, status, told_by, people, source, content, span (sqlite Row or dict). Returns {id, owner, audience, reasons, mentions_loved_one}."""
    def g(k):
        try:
            return row[k]
        except (KeyError, IndexError):
            return None
    content, told_by, source, people = g("content") or "", (g("told_by") or "").lower(), g("source") or "", g("people") or ""
    mentions = bool(MENTIONS_LOVED_ONE.search(content) or MENTIONS_LOVED_ONE.search(people))
    owner, why = "unknown", "no rule recognises where this came from"
    if privacy.is_private(content):
        owner, why = "loved_one", "looks like the loved one's school work (kept for the loved one only)"
    elif told_by == "loved_one" or source.startswith("loved_one:"):
        owner, why = "loved_one", "told by the loved one"
    elif told_by == "owner" or source.startswith("owner:"):
        owner, why = "owner", "told by the owner" + (" (mentions the loved one; still the owner's)" if mentions else "")
    elif source.startswith("evolve:unverified"):
        owner, why = "owner", "research the owner accepted with his PIN"
    elif source.startswith("auto:conversation-summary"):
        sp = speakers if speakers is not None else None
        if not sp:
            owner, why = "unknown", "conversation summary with no recorded speakers"
        elif sp == {"owner"}:
            owner, why = "owner", "only the owner spoke in this conversation"
        elif sp == {"loved_one"}:
            owner, why = "loved_one", "only the loved one spoke in this conversation"
        elif sp == {"owner", "loved_one"}:
            owner, why = "shared", "both the owner and the loved one were in this conversation"
        elif "loved_one" not in sp and _unidentified_is_owner() and not POINTS_TO_LOVED_ONE.search(content):
            owner, why = "owner", "unidentified speaker, but nothing here points to the loved one (rule the owner approved 2026-11-18; a guess, kept to his view only)"
        else:
            owner, why = "unknown", "someone unidentified spoke in this conversation (" + ", ".join(sorted(sp)) + ")"
    return {"id": g("id"), "owner": owner, "audience": list(AUDIENCE[owner]), "reasons": [why], "mentions_loved_one": mentions}


def visible(cls: dict, viewer: str | None, rules: tuple | list = ()) -> tuple[bool, str]:
    """May `viewer` ('owner' | 'loved_one' | None) see an item classified as `cls`? viewer None = Echo Evolve's own internal work: only items meant for both people.
    `rules` are approved sharing rules (step 3.3): {"scope": "memory", "id": <the item's id, e.g. "memory:4">, "to": "owner"|"loved_one"|"both"}; a rule opens exactly the item it names,
    for exactly the people it names, and nothing is shared by default."""
    aud = set(cls.get("audience") or ())
    need = {viewer} if viewer in ("owner", "loved_one") else {"owner", "loved_one"}
    if need <= aud:
        return True, "audience includes " + ("/".join(sorted(need)))
    for r in rules or ():
        if r.get("scope") == "memory" and r.get("id") == cls.get("id"):
            allowed = {"owner", "loved_one"} if r.get("to") == "both" else {r.get("to")}
            if need <= allowed:
                return True, "shared by an approved rule"
    who = "Echo's internal work" if viewer not in ("owner", "loved_one") else viewer
    return False, f"owned by {cls.get('owner')}: not for {who} without an approved sharing rule"


def classify_id(mid: int | str, db=None) -> dict:
    """One memory by id ('12' or 'memory:12'), read-only. A memory that is hidden (forgotten) or does not exist is `unknown`: visible to nobody."""
    try:
        n = int(str(mid).split(":")[-1])
    except ValueError:
        return {"id": mid, "owner": "unknown", "audience": [], "reasons": ["not a memory id"], "mentions_loved_one": False}
    own = db is None
    try:
        db = db or ro.open_ro()
        r = db.execute("SELECT id, kind, status, told_by, people, source, content, span FROM memories WHERE id=? AND coalesce(hidden,0)=0", (n,)).fetchone()
        if r is None:
            return {"id": f"memory:{n}", "owner": "unknown", "audience": [], "reasons": ["memory not found or forgotten"], "mentions_loved_one": False}
        sp = speakers_of_span(db, r["span"]) if (r["source"] or "").startswith("auto:conversation-summary") else None
        return classify_memory(r, sp) | {"id": f"memory:{n}"}
    except Exception:  # noqa: BLE001
        return {"id": f"memory:{n}", "owner": "unknown", "audience": [], "reasons": ["memory database not readable"], "mentions_loved_one": False}
    finally:
        if own and db is not None:
            db.close()


def classify_all(db=None) -> list[dict]:
    """Every active (not hidden) memory, classified. Read-only."""
    own = db is None
    db = db or ro.open_ro()
    try:
        out = []
        for r in db.execute("SELECT id, kind, status, told_by, people, source, content, span FROM memories WHERE coalesce(hidden,0)=0"):
            sp = speakers_of_span(db, r["span"]) if (r["source"] or "").startswith("auto:conversation-summary") else None
            out.append(classify_memory(r, sp) | {"id": f"memory:{r['id']}", "kind": r["kind"], "status": r["status"]})        # same id form as classify_id and the sharing rules
        return out
    finally:
        if own:
            db.close()


def report(db=None) -> dict:
    """Counts by owner and by reason: what the rules do to the real data (read-only)."""
    rows = classify_all(db)
    by_owner: dict = {o: 0 for o in OWNERS}
    by_reason: dict = {}
    for r in rows:
        by_owner[r["owner"]] += 1
        by_reason[r["reasons"][0]] = by_reason.get(r["reasons"][0], 0) + 1
    return {"memories": len(rows), "by_owner": by_owner, "by_reason": dict(sorted(by_reason.items(), key=lambda kv: -kv[1])),
            "mention_loved_one_but_owners": sum(1 for r in rows if r["owner"] == "owner" and r["mentions_loved_one"]),
            "restricted_to_nobody": by_owner["unknown"]}
