"""Knowledge-graph query layer over Echo's EXISTING tables (entities, facts, relations, memories, conflicts, dream_links). Read-only: no second graph.

Every claim is labelled with a CLASS and its provenance:
  verified       checked against an outside source by an approved check (table `verifications` in evolve.sqlite). Nothing is verified automatically.
  user_provided  told to Echo by the owner/the loved one (fact status original/confirmed)
  inferred       Echo's own automatic reading of a memory, or learned from a document/web page (not confirmed by a person)
  speculative    only a statistical or dream link (memory<->memory 'related', 'repeats', dream_links); never stated as fact
The class is the WEAKEST of the evidence on a path. Anything from the loved one's school work or a forgotten (hidden) memory is left out.
"""
from __future__ import annotations

import json
import sqlite3

import re
from collections import deque

from core import privacy

from . import ro, store

CLASSES = ("verified", "user_provided", "inferred", "speculative")
RANK = {c: i for i, c in enumerate(CLASSES)}            # lower = stronger
SINGLE = {"lives_in", "works_at", "works_as", "happened_on", "happened_at", "married_to", "first_job"}    # one answer at a time: two different ones may contradict


def weakest(*cs: str) -> str:
    return max(cs, key=lambda c: RANK.get(c, 3)) if cs else "speculative"


def fact_class(status: str, verified: bool = False) -> str:
    if verified:
        return "verified"
    return "user_provided" if status in ("original", "confirmed") else "inferred"


def memory_trust(status: str | None, told_by: str | None, source: str | None) -> str:
    """the owner's rule (2026-11-17): a fact read from a memory that a PERSON confirmed (told by the owner or the loved one, or from a owner:/loved_one: source, status confirmed) shows as `user_provided`.
    The fact is still Echo's READING of that memory, so the stored status is never changed and is always shown next to this class; `verified` still needs an explicit verification."""
    tb, src = (told_by or "").lower(), source or ""
    return "user_provided" if status == "confirmed" and (tb in ("owner", "loved_one") or src.startswith(("owner:", "loved_one:"))) else "inferred"


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


class Graph:
    def __init__(self, db_path=None):
        self.db = ro.open_ro(db_path)
        self._ver = self._verified()
        self._trust_cache: dict = {}

    def close(self) -> None:
        self.db.close()

    def _verified(self) -> set[tuple[str, int]]:
        try:
            with store.conn() as c:
                return {(r["kind"], r["item_id"]) for r in c.execute("SELECT kind, item_id FROM verifications")}
        except Exception:  # noqa: BLE001
            return set()

    def _mem_info(self, mid: int | None) -> dict:
        """Where the supporting memory came from (provenance): its own status/source/who told it. The FACT is still Echo's reading of it."""
        r = self.db.execute("SELECT status, source, told_by FROM memories WHERE id=?", (mid,)).fetchone() if mid else None
        return {"memory_status": r["status"], "memory_source": r["source"], "told_by": r["told_by"]} if r else {}

    def _trust(self, mid: int | None) -> str:
        if mid is None:
            return "inferred"
        if mid not in self._trust_cache:
            r = self.db.execute("SELECT status, told_by, source FROM memories WHERE id=?", (mid,)).fetchone()
            self._trust_cache[mid] = memory_trust(r["status"], r["told_by"], r["source"]) if r else "inferred"
        return self._trust_cache[mid]

    def claim_of(self, r) -> tuple[str, str]:
        """(effective class, stored class) for a facts row. Effective = stored, unless the stored class is only `inferred` and the memory it came from was confirmed by a person."""
        stored = fact_class(r["status"], ("fact", r["id"]) in self._ver)
        return (stored if stored != "inferred" else self._trust(r["memory_id"])), stored

    def _ok_memory(self, mid: int | None) -> bool:
        if mid is None:
            return True
        r = self.db.execute("SELECT content, hidden FROM memories WHERE id=?", (mid,)).fetchone()
        return bool(r) and r["hidden"] is None and not privacy.is_private(r["content"])

    # ---- entities ----
    def find(self, name: str, limit: int = 5) -> list[dict]:
        q = _norm(name)
        if not q:
            return []
        rows = self.db.execute("SELECT DISTINCT e.id, e.type, e.name, e.mentions FROM entities e LEFT JOIN aliases a ON a.entity_id=e.id "
                               "WHERE lower(e.name)=? OR a.alias=? COLLATE NOCASE ORDER BY e.mentions DESC LIMIT ?", (q, q, limit)).fetchall()
        if not rows:
            rows = self.db.execute("SELECT id, type, name, mentions FROM entities WHERE lower(name) LIKE ? ORDER BY mentions DESC LIMIT ?",
                                   (f"%{q}%", limit)).fetchall()
        return [dict(r) for r in rows if not privacy.is_private(r["name"])]

    def _name(self, eid: int) -> str:
        r = self.db.execute("SELECT name FROM entities WHERE id=?", (eid,)).fetchone()
        return r["name"] if r else f"#{eid}"

    def facts_of(self, eid: int, limit: int = 40) -> list[dict]:
        rows = self.db.execute("SELECT * FROM facts WHERE (subject_id=? OR object_id=?) AND retired IS NULL ORDER BY confidence DESC, id DESC LIMIT ?",
                               (eid, eid, limit * 2)).fetchall()
        out = []
        for r in rows:
            if not self._ok_memory(r["memory_id"]) or privacy.is_private(r["span"]):
                continue
            eff, stored = self.claim_of(r)
            out.append({"id": r["id"], "subject": self._name(r["subject_id"]), "predicate": r["predicate"],
                        "object": self._name(r["object_id"]) if r["object_id"] else r["value"], "subject_id": r["subject_id"], "object_id": r["object_id"],
                        "claim": eff, "stored_claim": stored, "claim_basis": "read from a memory a person confirmed" if eff != stored else None, "confidence": r["confidence"],
                        "source": r["source"], "memory_id": r["memory_id"], "created": r["created"]} | self._mem_info(r["memory_id"]))
        return out[:limit]

    def entity(self, eid: int) -> dict | None:
        r = self.db.execute("SELECT * FROM entities WHERE id=?", (eid,)).fetchone()
        if not r or privacy.is_private(r["name"]):
            return None
        return {"id": r["id"], "type": r["type"], "name": r["name"], "mentions": r["mentions"], "facts": self.facts_of(eid)}

    # ---- connections ----
    def _edges(self, eid: int) -> list[dict]:
        """Entities one step away: through a fact (strong, class from the fact) or by being mentioned in the same memory (weak: inferred)."""
        out: dict[int, dict] = {}
        for f in self.facts_of(eid, 100):
            other = f["object_id"] if f["subject_id"] == eid else f["subject_id"]
            if other and other != eid:
                e = {"to": other, "via": f"{f['subject']} {f['predicate']} {f['object']}", "claim": f["claim"], "memory_id": f["memory_id"]}
                if other not in out or RANK[e["claim"]] < RANK[out[other]["claim"]]:
                    out[other] = e
        rows = self.db.execute("SELECT r2.b_id AS other, r1.a_id AS mid, COUNT(*) OVER (PARTITION BY r2.b_id) AS n FROM relations r1 JOIN relations r2 "
                               "ON r1.a_type='memory' AND r2.a_type='memory' AND r1.a_id=r2.a_id AND r1.rel='mentions' AND r2.rel='mentions' "
                               "WHERE r1.b_type='entity' AND r1.b_id=? AND r2.b_type='entity' AND r2.b_id<>? LIMIT 400", (eid, eid)).fetchall()
        for r in rows:
            if r["other"] not in out and self._ok_memory(r["mid"]):
                out[r["other"]] = {"to": r["other"], "via": f"mentioned together in memory {r['mid']}", "claim": "inferred", "memory_id": r["mid"]}
        return list(out.values())

    def neighbors(self, eid: int, limit: int = 20) -> list[dict]:
        es = sorted(self._edges(eid), key=lambda e: RANK[e["claim"]])[:limit]
        return [e | {"name": self._name(e["to"])} for e in es]

    def path(self, a: int, b: int, max_depth: int = 4) -> dict | None:
        """Shortest chain of connections from a to b, with the weakest claim class on it. None if not connected within max_depth."""
        if a == b:
            return {"hops": [], "claim": "verified", "length": 0}
        prev: dict[int, tuple[int, dict]] = {}
        seen, dq = {a}, deque([(a, 0)])
        while dq:
            cur, d = dq.popleft()
            if d >= max_depth:
                continue
            for e in self._edges(cur):
                n = e["to"]
                if n in seen:
                    continue
                seen.add(n)
                prev[n] = (cur, e)
                if n == b:
                    hops, x = [], b
                    while x != a:
                        p, ed = prev[x]
                        hops.append({"from": self._name(p), "to": self._name(x), "via": ed["via"], "claim": ed["claim"], "memory_id": ed["memory_id"]})
                        x = p
                    hops.reverse()
                    return {"hops": hops, "claim": weakest(*[h["claim"] for h in hops]), "length": len(hops)}
                dq.append((n, d + 1))
        return None

    # ---- time (Phase 7: temporal edges, derived from the memories' own timestamps, nothing stored) ----
    def timeline(self, eid: int, limit: int = 20) -> list[dict]:
        """The memories that mention this entity, oldest first, each linked to the one before it ('after' edge). A memory's own time, never a guessed one."""
        rows = self.db.execute("SELECT m.id, m.created, m.status, m.told_by, m.source FROM relations r JOIN memories m ON m.id=r.a_id "
                               "WHERE r.a_type='memory' AND r.rel='mentions' AND r.b_type='entity' AND r.b_id=? AND m.hidden IS NULL ORDER BY m.created, m.id LIMIT ?", (eid, limit * 2)).fetchall()
        out, prev = [], None
        for r in rows:
            if not self._ok_memory(r["id"]):
                continue
            out.append({"memory_id": r["id"], "at": r["created"], "after": prev, "claim": memory_trust(r["status"], r["told_by"], r["source"])})
            prev = r["id"]
        return out[:limit]

    def order(self, a: int, b: int) -> dict | None:
        """Which of two entities Echo heard about first (earliest mentioning memory of each). None if either was never mentioned in a visible memory."""
        first = {}
        for eid in (a, b):
            t = self.timeline(eid, 1)
            if not t:
                return None
            first[eid] = t[0]
        fa, fb = first[a], first[b]
        if fa["at"] == fb["at"]:
            return {"first": None, "note": "heard about at the same time", "claim": "inferred"}
        return {"first": self._name(a if fa["at"] < fb["at"] else b), "then": self._name(b if fa["at"] < fb["at"] else a),
                "memories": [fa["memory_id"], fb["memory_id"]], "claim": "inferred", "basis": "when the memories mentioning them were saved, not when things happened"}

    # ---- meaning (similarity links derived from the stored meaning vectors, nothing stored) ----
    def similar(self, memory_id: int, k: int = 5, min_sim: float = 0.78) -> list[dict]:
        """Memories whose meaning is close to this one. Reads the vectors Echo already made (memory/embed.py); a memory without a vector has no similar ones listed."""
        import array
        try:
            row = self.db.execute("SELECT vec FROM vectors WHERE memory_id=?", (memory_id,)).fetchone()
        except sqlite3.OperationalError:   # an older database with no meaning vectors yet
            return []
        if not row or not self._ok_memory(memory_id):
            return []
        v = array.array("f"); v.frombytes(row["vec"])
        scored = []
        for r in self.db.execute("SELECT memory_id, vec FROM vectors WHERE memory_id<>?", (memory_id,)):
            w = array.array("f"); w.frombytes(r["vec"])
            if len(w) != len(v):
                continue
            sim = sum(x * y for x, y in zip(v, w))
            if sim >= min_sim:
                scored.append((sim, r["memory_id"]))
        out = []
        for sim, mid in sorted(scored, reverse=True):
            if self._ok_memory(mid) and self.db.execute("SELECT hidden FROM memories WHERE id=?", (mid,)).fetchone()["hidden"] is None:
                out.append({"memory_id": mid, "similarity": round(sim, 3), "claim": "inferred", "basis": "close in meaning (not a stated fact)"})
            if len(out) >= k:
                break
        return out

    # ---- discoveries (dream links and approved insights, viewed IN PLACE as speculation; nothing is copied into the graph) ----
    def discoveries(self, limit: int = 30) -> list[dict]:
        out = []
        try:
            for r in self.db.execute("SELECT a_id, b_id, weight, source FROM dream_links WHERE status='active' ORDER BY created DESC LIMIT ?", (limit,)):
                if self._ok_memory(r["a_id"]) and self._ok_memory(r["b_id"]):
                    out.append({"kind": "dream_link", "memories": [r["a_id"], r["b_id"]], "strength": round(r["weight"], 2), "source": r["source"], "claim": "speculative"})
        except sqlite3.OperationalError:
            pass
        try:
            for r in self.db.execute("SELECT id, text, refs, approved_by FROM insights WHERE state='approved' ORDER BY approved DESC LIMIT ?", (limit,)):
                refs = json.loads(r["refs"] or "[]")
                if all(self._ok_memory(m) for m in refs) and not privacy.is_private(r["text"]):
                    out.append({"kind": "insight", "insight_id": r["id"], "text": r["text"], "memories": refs, "approved_by": r["approved_by"], "claim": "speculative"})
        except sqlite3.OperationalError:
            pass
        return out[:limit]

    # ---- contradictions (reported, never resolved) ----
    def contradictions(self, limit: int = 30) -> list[dict]:
        out = []
        for r in self.db.execute("SELECT * FROM conflicts WHERE status='open' ORDER BY score DESC LIMIT ?", (limit,)):
            if self._ok_memory(r["a"]) and self._ok_memory(r["b"]):
                out.append({"kind": "flagged_memories", "memories": [r["a"], r["b"]], "score": r["score"], "note": r["note"], "claim": "inferred"})
        q = ",".join("?" * len(SINGLE))
        rows = self.db.execute(f"SELECT * FROM facts WHERE retired IS NULL AND predicate IN ({q}) ORDER BY subject_id, predicate, id", tuple(SINGLE)).fetchall()
        groups: dict[tuple, dict[str, dict]] = {}
        for r in rows:
            if not self._ok_memory(r["memory_id"]):
                continue
            val = ("e", r["object_id"]) if r["object_id"] else ("v", _norm(r["value"]))
            groups.setdefault((r["subject_id"], r["predicate"]), {}).setdefault(str(val), r)
        for (sid, pred), vals in groups.items():
            if len(vals) > 1:
                rs = list(vals.values())
                out.append({"kind": "different_answers", "subject": self._name(sid), "predicate": pred,
                            "answers": [{"value": self._name(r["object_id"]) if r["object_id"] else r["value"], "memory_id": r["memory_id"],
                                         "claim": self.claim_of(r)[0], "stored_claim": self.claim_of(r)[1]} for r in rs],
                            "claim": weakest(*[self.claim_of(r)[0] for r in rs])})
        return out[:limit]

    def stats(self) -> dict:
        c, stored = {k: 0 for k in CLASSES}, {k: 0 for k in CLASSES}
        for (st, ms, tb, src, n) in self.db.execute("SELECT f.status, m.status, m.told_by, m.source, COUNT(*) FROM facts f LEFT JOIN memories m ON m.id=f.memory_id "
                                                    "WHERE f.retired IS NULL GROUP BY f.status, m.status, m.told_by, substr(m.source, 1, 6)"):
            s = fact_class(st)
            stored[s] += n
            c[s if s != "inferred" else memory_trust(ms, tb, src)] += n
        spec = self.db.execute("SELECT COUNT(*) FROM dream_links WHERE status='active'").fetchone()[0]
        c["speculative"] += spec
        stored["speculative"] += spec
        return {"entities": self.db.execute("SELECT COUNT(*) FROM entities").fetchone()[0], "claims_by_class": c, "stored_claims_by_class": stored,
                "rule": "a fact read from a memory a person confirmed shows as user_provided; the stored status is unchanged (the owner, 2026-11-17)"}
