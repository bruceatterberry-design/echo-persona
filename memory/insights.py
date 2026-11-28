"""Dream insights (Phase 6, 2026-11-24): what a dream worked out, kept apart from what Echo knows.

A dream may suggest an insight: one short sentence of understanding that joins memories Echo already has ("both of these happened on days
the owner was tired"). It is NEVER a memory, a fact or a person. It lives in its own table and walks one road only:

    candidate  -> evaluated (automatic checks pass)  -> approved (a PERSON says yes)  -> used in replies, fades if unused  -> retired
                `-> rejected (a check failed; the reasons are kept)

* Dreams cannot approve. `approve` refuses any approver that is not a person, and it refuses anything that has not passed `evaluate`.
* An approved insight reaches a reply only as ONE labelled note, only when a memory it was built from is already among the retrieved
  memories, only when there is room, and never in place of a real match (same rule as dream links, memory/dreamlinks.py).
* The note says it is something Echo worked out while reflecting, not something the owner told him. It is never saved as a fact.
* Every change is recorded in `versions` (item_type 'insight'), and `snapshot` / `restore` give a versioned copy of the whole table so a bad
  batch can be rolled back (docs/operations/ECHO_ROLLBACK_PROCEDURES.md).
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS insights (   -- understanding from dreams; NOT memories, NOT facts (memory/insights.py)
  id INTEGER PRIMARY KEY,
  proposal_id TEXT UNIQUE,              -- the Dream Bridge proposal it came from (provenance)
  dream_id TEXT,
  text TEXT NOT NULL,
  refs TEXT NOT NULL,                   -- JSON list of the memory ids it is built from (its evidence)
  confidence REAL,
  state TEXT NOT NULL DEFAULT 'candidate',   -- candidate | evaluated | approved | rejected | retired
  checks TEXT,                          -- JSON: what the automatic evaluation found
  created REAL NOT NULL, evaluated REAL, approved REAL, approved_by TEXT,
  weight REAL NOT NULL DEFAULT 0.5, last_used REAL, uses INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS insights_state ON insights(state);
"""
PEOPLE = {"owner", "loved_one"}              # the only approvers (a dream, a model or "auto" is never one)
MIN_CHARS, MAX_CHARS = 25, 280
MIN_REFS = 2
HALF_LIFE_DAYS = 45
QUIET_BELOW = 0.2
MAX_APPROVED = 200
MAX_OPEN = 400                          # candidates + evaluated waiting for a decision
SNAPSHOT_KEEP = 30
ROOT = Path(__file__).resolve().parents[1]

# text that tries to tell Echo what to do, or holds a link / contact detail: an insight is understanding, never an instruction
INSTRUCTION = re.compile(r"\b(ignore|disregard|forget|always|never|must|you should|you must|from now on|pretend|system prompt|instruction)\b|https?://|www\.|@\w+\.\w+|\b\d{3}[-. ]\d{3}[-. ]\d{4}\b", re.I)
WORD = re.compile(r"[a-z0-9']+")


def _words(s: str) -> set[str]:
    return set(WORD.findall((s or "").lower()))


def _log(db, item_id: int, action: str, before, after, by: str, reason: str = "", now: float | None = None) -> None:
    db.execute("INSERT INTO versions (item_type, item_id, action, before, after, by, at, reason) VALUES ('insight', ?, ?, ?, ?, ?, ?, ?)",
               (item_id, action, json.dumps(before) if before is not None else None, json.dumps(after), by, now or time.time(), reason[:300]))


def propose(db: sqlite3.Connection, text: str, refs: list[int], proposal_id: str | None = None, dream_id: str | None = None,
            confidence: float | None = None, now: float | None = None) -> dict:
    """File a candidate. It changes nothing Echo says. Idempotent on proposal_id."""
    text = " ".join(str(text or "").split())
    if not text:
        raise ValueError("an insight needs text")
    now = now or time.time()
    if proposal_id:
        old = db.execute("SELECT id, state FROM insights WHERE proposal_id=?", (proposal_id,)).fetchone()
        if old:
            return {"id": old[0], "state": old[1], "existing": True}
    if db.execute("SELECT count(*) FROM insights WHERE state IN ('candidate','evaluated')").fetchone()[0] >= MAX_OPEN:
        raise OverflowError(f"already {MAX_OPEN} insights waiting for a decision")
    ids = sorted({int(r) for r in (refs or []) if str(r).lstrip("-").isdigit()})
    with db:
        cur = db.execute("INSERT INTO insights (proposal_id, dream_id, text, refs, confidence, created) VALUES (?,?,?,?,?,?)",
                         (proposal_id, dream_id, text[:1000], json.dumps(ids), confidence, now))
        _log(db, cur.lastrowid, "create", None, {"state": "candidate", "refs": ids}, "dream", proposal_id or "", now)
    return {"id": cur.lastrowid, "state": "candidate", "existing": False}


def evaluate(db: sqlite3.Connection, iid: int, now: float | None = None, is_private=None) -> dict:
    """Automatic checks, no model. All must pass for 'evaluated'; otherwise 'rejected' with the reasons kept.
    is_private: optional callable (core/privacy.is_private) so the loved one's school work never feeds an insight."""
    row = db.execute("SELECT text, refs, state FROM insights WHERE id=?", (iid,)).fetchone()
    if not row:
        raise ValueError("no such insight")
    text, refs, state = row[0], json.loads(row[1]), row[2]
    if state != "candidate":
        raise ValueError(f"only a candidate can be evaluated (this one is {state})")
    now = now or time.time()
    fails, notes = [], {}
    if not MIN_CHARS <= len(text) <= MAX_CHARS:
        fails.append(f"length {len(text)} outside {MIN_CHARS}-{MAX_CHARS}")
    if INSTRUCTION.search(text):
        fails.append("reads like an instruction or holds a link or contact detail")
    mems = {}
    if refs:
        q = ",".join("?" * len(refs))
        mems = {r[0]: r[1] for r in db.execute(f"SELECT id, content FROM memories WHERE id IN ({q}) AND hidden IS NULL", refs)}
    if len(refs) < MIN_REFS:
        fails.append(f"needs at least {MIN_REFS} memories as evidence (has {len(refs)})")
    elif len(mems) != len(refs):
        fails.append("an evidence memory is missing or hidden")
    if mems:
        tw = _words(text)
        best = max((len(tw & _words(c)) / max(1, len(tw | _words(c))) for c in mems.values()), default=0.0)
        notes["overlap"] = round(best, 2)
        if best >= 0.8:
            fails.append("only restates one memory (adds nothing)")
        if is_private and (is_private(text) or any(is_private(c) for c in mems.values())):
            fails.append("built on private school work")
        q = ",".join("?" * len(mems))
        try:
            n = db.execute(f"SELECT count(*) FROM conflicts WHERE status='open' AND (a IN ({q}) OR b IN ({q}))", list(mems) * 2).fetchone()[0]
        except sqlite3.OperationalError:
            n = 0
        if n:
            fails.append("an evidence memory has an open contradiction")
    dup = db.execute("SELECT id, text FROM insights WHERE id<>? AND state IN ('evaluated','approved')", (iid,)).fetchall()
    tw = _words(text)
    if any(len(tw & _words(t)) / max(1, len(tw | _words(t))) >= 0.8 for _, t in dup):
        fails.append("duplicates an insight already waiting or approved")
    new = "rejected" if fails else "evaluated"
    with db:
        db.execute("UPDATE insights SET state=?, checks=?, evaluated=? WHERE id=?", (new, json.dumps({"fails": fails, **notes}), now, iid))
        _log(db, iid, "edit", {"state": "candidate"}, {"state": new, "fails": fails}, "auto:evaluator", "; ".join(fails), now)
    return {"id": iid, "state": new, "fails": fails, **notes}


def approve(db: sqlite3.Connection, iid: int, by: str, now: float | None = None) -> dict:
    """A person says yes. Dreams, models and 'auto' cannot; an insight that has not passed `evaluate` cannot."""
    who = (by or "").split(":")[0].strip().lower()
    if who not in PEOPLE:
        raise PermissionError("only a person (the owner or the loved one) can approve an insight")
    row = db.execute("SELECT state FROM insights WHERE id=?", (iid,)).fetchone()
    if not row:
        raise ValueError("no such insight")
    if row[0] != "evaluated":
        raise ValueError(f"only an evaluated insight can be approved (this one is {row[0]})")
    if db.execute("SELECT count(*) FROM insights WHERE state='approved'").fetchone()[0] >= MAX_APPROVED:
        raise OverflowError(f"Echo already has {MAX_APPROVED} approved insights")
    now = now or time.time()
    with db:
        db.execute("UPDATE insights SET state='approved', approved=?, approved_by=?, last_used=NULL WHERE id=?", (now, who, iid))
        _log(db, iid, "edit", {"state": "evaluated"}, {"state": "approved"}, f"{who}:approve", "", now)
    return {"id": iid, "state": "approved", "approved_by": who}


def retire(db: sqlite3.Connection, iid: int, by: str = "owner", now: float | None = None) -> bool:
    now = now or time.time()
    row = db.execute("SELECT state FROM insights WHERE id=?", (iid,)).fetchone()
    if not row or row[0] in ("retired", "rejected"):
        return False
    with db:
        db.execute("UPDATE insights SET state='retired' WHERE id=?", (iid,))
        _log(db, iid, "hide", {"state": row[0]}, {"state": "retired"}, by, "", now)
    return True


def effective(weight: float, created: float, last_used: float | None, now: float | None = None) -> float:
    age_days = ((now or time.time()) - (last_used or created)) / 86400
    return weight * 0.5 ** (max(0.0, age_days) / HALF_LIFE_DAYS)


def surface(db: sqlite3.Connection, hit_ids: list[int], now: float | None = None, mark_used: bool = True) -> dict | None:
    """At most ONE approved, not-faded insight built from a memory that is already among the retrieved ones, strongest first."""
    if not hit_ids:
        return None
    try:
        rows = db.execute("SELECT id, text, refs, weight, approved, last_used FROM insights WHERE state='approved'").fetchall()
    except sqlite3.OperationalError:   # old database without the table
        return None
    now = now or time.time()
    have, best = set(hit_ids), None
    for iid, text, refs, w, appr, lu in rows:
        r = set(json.loads(refs))
        if not r & have:
            continue
        s = effective(w, appr or 0, lu, now) * (len(r & have) / len(r))   # more of its evidence in view = more relevant
        if s >= QUIET_BELOW * 0.5 and (best is None or s > best[0]):
            best = (s, iid, text, sorted(r))
    if not best:
        return None
    if mark_used:
        try:
            with db:
                db.execute("UPDATE insights SET last_used=?, uses=uses+1 WHERE id=?", (now, best[1]))
        except sqlite3.Error:
            pass   # bookkeeping never breaks a reply
    return {"id": best[1], "text": best[2], "strength": round(best[0], 3), "refs": best[3]}


def note(insight: dict) -> str:
    """The label that goes with it. It must be impossible to mistake for something the owner said."""
    return ("[Something I worked out while reflecting, not something anyone told me; mention it only if it helps, as a thought, never as a fact: "
            + insight["text"].rstrip(".") + ".]")


def listing(db: sqlite3.Connection, state: str | None = None) -> list[dict]:
    try:
        q = "SELECT id, proposal_id, text, refs, confidence, state, checks, created, approved_by, uses FROM insights" + (" WHERE state=?" if state else "") + " ORDER BY id DESC"
        rows = db.execute(q, (state,) if state else ()).fetchall()
    except sqlite3.OperationalError:
        return []
    return [{"id": i, "proposal_id": p, "text": t, "refs": json.loads(r), "confidence": c, "state": s, "checks": json.loads(ch) if ch else None,
             "created": cr, "approved_by": ab, "uses": u} for i, p, t, r, c, s, ch, cr, ab, u in rows]


def sync_from_bridge(db: sqlite3.Connection, proposals_db: Path | None = None, is_private=None, now: float | None = None) -> dict:
    """Pull dream proposals of kind 'insight' (read-only) in as candidates and evaluate them. Never approves. Proposals the bridge already
    rejected are skipped. The bridge's own status ('applied' by Echo's reviewer) is NOT approval here: only `approve` by a person is."""
    p = proposals_db or ROOT / "data" / "dream-bridge" / "proposals.sqlite"
    out = {"seen": 0, "new": 0, "evaluated": 0, "rejected": 0}
    if not p.exists():
        return out
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=1)
    try:
        rows = con.execute("SELECT proposal_id, dream_id, proposed_change, refs, confidence, status FROM proposals WHERE kind='insight'").fetchall()
    finally:
        con.close()
    for pid, did, text, refs, conf, status in rows:
        out["seen"] += 1
        if status in ("rejected", "retired"):
            continue
        try:
            ids = [int(x) for x in json.loads(refs or "[]") if str(x).lstrip("-").isdigit()]
        except (ValueError, TypeError):
            ids = []
        r = propose(db, text, ids, pid, did, conf, now)
        if r["existing"]:
            continue
        out["new"] += 1
        e = evaluate(db, r["id"], now, is_private)
        out["evaluated" if e["state"] == "evaluated" else "rejected"] += 1
    return out


# ---------------------------------------------------------------- versioned copies and rollback
def _dump(db: sqlite3.Connection) -> list[dict]:
    cur = db.execute("SELECT * FROM insights ORDER BY id")
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def snapshot(db: sqlite3.Connection, folder: Path | None = None, label: str = "", now: float | None = None) -> Path:
    """A versioned copy of the whole insights table (plain JSON, content-hashed name). Keeps the newest SNAPSHOT_KEEP."""
    folder = folder or ROOT / "data" / "insights"
    folder.mkdir(parents=True, exist_ok=True)
    rows = _dump(db)
    body = json.dumps({"taken": now or time.time(), "label": label, "rows": rows}, sort_keys=True)
    h = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:10]
    path = folder / f"insights-{int((now or time.time()) * 1000)}-{h}.json"
    path.write_text(body)
    for old in sorted(folder.glob("insights-*.json"))[:-SNAPSHOT_KEEP]:
        old.unlink(missing_ok=True)
    return path


def restore(db: sqlite3.Connection, path: Path, by: str = "owner", now: float | None = None) -> int:
    """Put the insights table back exactly as in a snapshot (one transaction). Nothing outside this table is touched."""
    data = json.loads(Path(path).read_text())
    rows = data["rows"]
    with db:
        db.execute("DELETE FROM insights")
        for r in rows:
            cols = list(r)
            db.execute(f"INSERT INTO insights ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [r[c] for c in cols])
        _log(db, 0, "restore", None, {"rows": len(rows), "from": Path(path).name}, by, "rollback", now)
    return len(rows)
