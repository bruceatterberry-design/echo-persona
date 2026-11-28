"""Improvement proposals and the owner's approval. Creating a proposal changes nothing. Approving one needs the PIN (and, over HTTP, the admin header),
and only marks it approved: APPLYING a change is Stage 6 and will never happen from here. Echo (the engine) can create and withdraw proposals but
cannot approve them: `decide` is only reachable from routes/CLI that need the PIN."""
from __future__ import annotations

import json
import time

from . import audit, pin, store

FIELDS = ("title", "problem", "solution", "files", "deps", "benefits", "risks", "benchmark", "rollback", "risk_class")


def add(p: dict) -> int | None:
    """Add a pending proposal unless one with the same title is already pending. Returns its id (None = duplicate)."""
    title = str(p.get("title", ""))[:200]
    if not title:
        return None
    with store.conn() as c:
        if c.execute("SELECT 1 FROM proposals WHERE title=? AND status='pending'", (title,)).fetchone():
            return None
        v = {k: (json.dumps(p.get(k) or []) if k in ("files", "deps") else str(p.get(k, ""))[:2000]) for k in FIELDS if k != "title"}
        i = c.execute("INSERT INTO proposals (created,title,problem,solution,files,deps,benefits,risks,benchmark,rollback,risk_class) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (time.time(), title, v["problem"], v["solution"], v["files"], v["deps"], v["benefits"], v["risks"], v["benchmark"], v["rollback"],
                       v["risk_class"] if v["risk_class"] in ("low", "production", "protected", "lesson") else "production")).lastrowid
    audit.log("proposal.created", proposal=i, title=title[:80])
    return i


def decide(pid: int, approve: bool, pin_code: str, by: str = "owner") -> dict:
    """Approve or reject. Needs the PIN every time. Protected-class proposals (security, authentication, model weights outside the LoRA path) can never be approved here."""
    if not pin.verify(pin_code):
        return {"ok": False, "why": "pin refused" + (f" (locked for {pin.locked_for()} s)" if pin.locked_for() else "")}
    with store.conn() as c:
        r = c.execute("SELECT status, risk_class FROM proposals WHERE id=?", (pid,)).fetchone()
        if not r:
            return {"ok": False, "why": "no such proposal"}
        if r["status"] != "pending":
            return {"ok": False, "why": f"already {r['status']}"}
        if approve and r["risk_class"] == "protected":
            audit.log("proposal.blocked_protected", actor=by, proposal=pid)
            return {"ok": False, "why": "protected changes can't be approved from here"}
        st = "approved" if approve else "rejected"
        c.execute("UPDATE proposals SET status=?, decided=?, decided_by=? WHERE id=?", (st, time.time(), by, pid))
    audit.log("proposal." + st, actor=by, proposal=pid)
    return {"ok": True, "status": st}
