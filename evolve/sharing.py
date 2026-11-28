"""Sharing rules (Directive Stage 3, step 3.3): the ONLY way an item that is not meant for a person becomes visible to them. Nothing is shared by default.

  * A rule names exactly ONE item ("memory:4", "episode:2", "fact:9") and exactly who gets it (owner | loved_one | both). There are no wildcard or category rules: a rule opens one door.
  * Anyone (Echo, a task) may REQUEST a rule; it is `pending` and changes nothing. Only the owner's PIN approves it (same lockout as every other approval); Echo cannot approve.
  * the loved one-owned items (her school work and anything she told Echo) can NEVER be shared from here: the owner's decision of 2026-11-17 is that her school items stay the loved one-only, and her own
    information needs her own consent flow, which does not exist yet. Requests for them are refused with that reason.
  * Approved rules are read by evolve/unified.py, evolve/ownership.py and the orchestrator workspace through `active_rules()` (which fails closed: any trouble = no rules).
  * Revoking a rule needs the PIN too. Everything is audited (the PIN never is). No item text is stored here: only ids, who, and the owner's reason.
Stored in Echo Evolve's own SQLite. Nothing here writes to Echo's memory."""
from __future__ import annotations

import re
import time

from . import audit, gate, pin, store

TO = ("owner", "loved_one", "both")
ITEM = re.compile(r"^(memory|episode|fact):\d{1,9}$")
MAX_PENDING = 200
REASON_MAX = 200

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sharing_rules (id INTEGER PRIMARY KEY, created REAL NOT NULL, item_id TEXT NOT NULL, to_who TEXT NOT NULL, reason TEXT, requested_by TEXT,
  status TEXT NOT NULL DEFAULT 'pending', decided REAL, decided_by TEXT);
CREATE INDEX IF NOT EXISTS sharing_status ON sharing_rules(status, item_id);
"""


def _conn():
    c = store.conn()
    c.executescript(_SCHEMA)
    return c


def active_rules() -> list[dict]:
    """The approved rules in the form ownership.visible() reads. Never raises: if anything is wrong, nothing is shared."""
    try:
        with _conn() as c:
            return [{"scope": "memory", "id": r["item_id"], "to": r["to_who"]} for r in c.execute("SELECT item_id, to_who FROM sharing_rules WHERE status='approved'")]
    except Exception:  # noqa: BLE001
        return []


def list_(status: str | None = None, limit: int = 50) -> list[dict]:
    q, a = "SELECT * FROM sharing_rules", []
    if status:
        q += " WHERE status=?"
        a.append(status)
    with _conn() as c:
        return [dict(r) for r in c.execute(q + " ORDER BY id DESC LIMIT ?", (*a, limit))]


def request(item_id: str, to: str, reason: str = "", by: str = "echo", db_path=None) -> dict:
    """Ask for a rule. Creates a PENDING rule (no effect) or refuses with the reason."""
    if not gate.allowed():
        return {"ok": False, "why": "Echo Evolve is closed; no new requests"}
    if not ITEM.match(item_id or ""):
        return {"ok": False, "why": "an item id looks like memory:12, episode:3 or fact:9"}
    if to not in TO:
        return {"ok": False, "why": "to must be owner, loved_one or both"}
    from . import ownership, unified
    cls = next((r["_cls"] for r in unified.build(db_path) if r["rid"] == item_id), None)
    if cls is None:
        return {"ok": False, "why": "no such item (or it was forgotten)"}
    if cls["owner"] == "loved_one":
        return {"ok": False, "why": "the loved one-owned items (her school work and what she told Echo) stay the loved one-only: this cannot be shared from here"}
    need = {"owner", "loved_one"} if to == "both" else {to}
    if need <= set(cls["audience"]):
        return {"ok": False, "why": f"already visible to {to}"}
    with _conn() as c:
        dup = c.execute("SELECT id, status FROM sharing_rules WHERE item_id=? AND to_who=? AND status IN ('pending','approved')", (item_id, to)).fetchone()
        if dup:
            return {"ok": True, "id": dup["id"], "duplicate": True, "status": dup["status"]}
        if c.execute("SELECT COUNT(*) FROM sharing_rules WHERE status='pending'").fetchone()[0] >= MAX_PENDING:
            return {"ok": False, "why": f"{MAX_PENDING} requests are already waiting for the owner"}
        rid = c.execute("INSERT INTO sharing_rules (created, item_id, to_who, reason, requested_by) VALUES (?,?,?,?,?)",
                        (time.time(), item_id, to, (reason or "")[:REASON_MAX], (by or "echo")[:40])).lastrowid
    audit.log("sharing.requested", actor=by[:40], rule=rid, item=item_id, to=to)
    return {"ok": True, "id": rid, "status": "pending"}


def _decide_one(rule_id: int, approve: bool, by: str) -> dict:
    with _conn() as c:
        r = c.execute("SELECT status FROM sharing_rules WHERE id=?", (rule_id,)).fetchone()
        if not r:
            return {"ok": False, "id": rule_id, "why": "no such rule"}
        if r["status"] != "pending":
            return {"ok": False, "id": rule_id, "why": f"already {r['status']}"}
        st = "approved" if approve else "rejected"
        c.execute("UPDATE sharing_rules SET status=?, decided=?, decided_by=? WHERE id=?", (st, time.time(), by, rule_id))
    audit.log("sharing." + st, actor=by, rule=rule_id)
    return {"ok": True, "id": rule_id, "status": st}


def decide(rule_ids: list[int] | int, approve: bool, pin_code: str, by: str = "owner") -> dict:
    """Approve or reject one or several pending rules with ONE PIN entry. The PIN is checked once (so several rules cost one attempt) and is never logged."""
    ids = [rule_ids] if isinstance(rule_ids, int) else list(rule_ids)
    if not ids:
        return {"ok": False, "why": "no rules given"}
    if not pin.verify(pin_code):
        return {"ok": False, "why": "pin refused" + (f" (locked for {pin.locked_for()} s)" if pin.locked_for() else "")}
    results = [_decide_one(i, approve, by) for i in ids]
    return {"ok": all(r["ok"] for r in results), "results": results}


def revoke(rule_id: int, pin_code: str, by: str = "owner") -> dict:
    """Withdraw an approved rule (the item goes back to its owner's audience). Needs the PIN."""
    if not pin.verify(pin_code):
        return {"ok": False, "why": "pin refused" + (f" (locked for {pin.locked_for()} s)" if pin.locked_for() else "")}
    with _conn() as c:
        r = c.execute("SELECT status FROM sharing_rules WHERE id=?", (rule_id,)).fetchone()
        if not r or r["status"] != "approved":
            return {"ok": False, "why": "no such approved rule"}
        c.execute("UPDATE sharing_rules SET status='revoked', decided=?, decided_by=? WHERE id=?", (time.time(), by, rule_id))
    audit.log("sharing.revoked", actor=by, rule=rule_id)
    return {"ok": True, "id": rule_id, "status": "revoked"}


def candidates(owner: str = "unknown", limit: int = 100, db_path=None) -> dict:
    """Items that no rule recognises (default owner `unknown`), with WHY (ids and reasons only, no text), so the owner can decide which deserve a rule."""
    from . import unified
    recs = [r for r in unified.build(db_path) if r["owner"] == owner]
    by_reason: dict = {}
    for r in recs:
        by_reason[r["owner_reason"]] = by_reason.get(r["owner_reason"], 0) + 1
    memories = [r for r in recs if r["rid"].startswith("memory:")]
    return {"owner": owner, "total": len(recs), "memories": len(memories), "by_reason": dict(sorted(by_reason.items(), key=lambda kv: -kv[1])[:10]),
            "sample": [{"rid": r["rid"], "reason": r["owner_reason"], "retention": r["retention"]} for r in memories[:limit]]}
