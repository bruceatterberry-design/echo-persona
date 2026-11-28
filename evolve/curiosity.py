"""Curiosity queue (Module 6, foundation): a PERSISTENT list of research questions with priorities, a size cap, a daily budget and quiet hours. Nothing runs by
itself: the queue only fills from (a) questions the owner adds, (b) the open questions of Echo's own outside-AI discussions. Echo's casual "gaps" and personal
questions are NOT researched (they're about people's lives; they stay with the owner). Every question passes the outbound guard before it can be queued.
States: queued -> submitted (sent to the Tower) -> done | failed | dismissed | expired.
Mortality (Section 10 step 3, the owner 2026-11-17, option 1): a queued question carries a `due` = the dream-window close (22:00 Chicago) of the day it was queued; at that time, if it was never
sent to the Tower, it is marked `expired` (the row is KEPT, only the queue stops offering it) and the expiry is logged to Echo's lineage log as an `expired` event (count and a one-line
summary of origins, never the question text). Items already `submitted` are in flight and never expire. Rows with no `due` (queued before this existed) never expire. trust is always 'speculative' for anything that comes back."""
from __future__ import annotations

import json
import re
import time

from core import lineage

from . import audit, config, paths, store
from .social import guard

OPEN = ("queued", "submitted")
MAX_OPEN = 50


def _toks(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", (s or "").lower()))


def enqueue(question: str, origin: str = "owner", priority: int = 5, task: str = "hypothesize") -> dict:
    q = re.sub(r"\s+", " ", (question or "").strip())[:600]
    if len(q) < 8:
        return {"ok": False, "why": "question too short"}
    sendable, why = guard.outbound(q, max_len=600)
    if not sendable:
        return {"ok": False, "why": "not queued: " + "; ".join(why)}
    pr = max(1, min(9, int(priority)))
    with store.conn() as c:
        rows = c.execute("SELECT id, question FROM queue WHERE status IN ('queued','submitted')").fetchall()
        if len(rows) >= MAX_OPEN:
            return {"ok": False, "why": f"queue is full ({MAX_OPEN})"}
        a = _toks(q)
        for r in rows:
            b = _toks(r["question"])
            if a and len(a & b) / len(a | b) >= 0.7:
                return {"ok": False, "why": "already queued", "id": r["id"]}
        now = time.time()
        i = c.execute("INSERT INTO queue (created, question, origin, priority, status, where_run, updated, trust, task, due) VALUES (?,?,?,?, 'queued', 'tower', ?, 'speculative', ?, ?)",
                      (now, q, origin[:60], pr, now, task, lineage.window_close(now))).lastrowid
    audit.log("curiosity.queued", item=i, origin=origin[:40], priority=pr)
    return {"ok": True, "id": i}


def from_discussion(discussion_id: int) -> list[int]:
    """Queue the open questions a discussion's conclusion left behind (priority 4)."""
    with store.conn() as c:
        r = c.execute("SELECT record FROM discussions WHERE id=?", (discussion_id,)).fetchone()
    if not r:
        return []
    concl = (json.loads(r["record"]).get("conclusion") or {})
    out = []
    for q in (concl.get("open_questions") or [])[:5]:
        res = enqueue(str(q), origin=f"discussion:{discussion_id}", priority=4)
        if res["ok"]:
            out.append(res["id"])
    return out


def dismiss(item_id: int) -> bool:
    with store.conn() as c:
        n = c.execute("UPDATE queue SET status='dismissed', updated=? WHERE id=? AND status IN ('queued','submitted')", (time.time(), item_id)).rowcount
    if n:
        audit.log("curiosity.dismissed", item=item_id)
    return bool(n)


def expire_due(now: float | None = None) -> dict:
    """Mark queued questions past their `due` as expired (rows kept) and log the expiry to the lineage log. Safe to call often; a lineage failure never blocks the queue."""
    now = now if now is not None else time.time()
    with store.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT id, origin, due FROM queue WHERE status='queued' AND due IS NOT NULL")]
        _, dead = lineage.split_expired(rows, now)
        for r in dead:
            c.execute("UPDATE queue SET status='expired', updated=? WHERE id=? AND status='queued'", (now, r["id"]))
    if not dead:
        return {"expired": 0}
    kinds: dict[str, int] = {}
    for r in dead:
        k = "discussion" if str(r["origin"]).startswith("discussion") else str(r["origin"])[:20]
        kinds[k] = kinds.get(k, 0) + 1
    summary = f"{len(dead)} research question{'s' if len(dead) != 1 else ''} not sent to the Tower before the dream window closed (" + ", ".join(f"{v} from {k}" for k, v in sorted(kinds.items())) + ")"
    audit.log("curiosity.expired", count=len(dead))
    try:
        lineage.log_expiry(len(dead), summary, paths.ROOT / "state" / "lineage.jsonl")      # the same file in production; an isolated EVOLVE_ROOT in tests
    except Exception:  # noqa: BLE001
        audit.log("curiosity.expiry_log_failed")
    return {"expired": len(dead), "summary": summary}


def next_item(now: float | None = None) -> dict | None:
    """Priority first, now with one urgency term: priority + urgency (0..1, rising as the window close nears), then oldest. Expired items are dropped first. Items that already failed 3 times are skipped."""
    now = now if now is not None else time.time()
    expire_due(now)
    with store.conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM queue WHERE status='queued' AND attempts < 3")]
    if not rows:
        return None
    return max(rows, key=lambda r: (r["priority"] + (lineage.urgency(r["due"], now) if r.get("due") else 0.0), -r["created"]))


def dispatched_today() -> int:
    t0 = time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d"))
    with store.conn() as c:
        return c.execute("SELECT COUNT(*) FROM queue WHERE submitted >= ?", (t0,)).fetchone()[0]


def budget_left() -> int:
    return max(0, int(config.load()["research"]["max_per_day"]) - dispatched_today())


def in_quiet(now: float | None = None, cfg: dict | None = None) -> bool:
    """Quiet hours: Echo must not start conversations or show notices. (Research dispatch to the Tower is not conversation, so it is not blocked by them.)"""
    q = (cfg or config.load())["quiet_hours"]
    lt = time.localtime(now or time.time())
    cur = lt.tm_hour * 60 + lt.tm_min
    try:
        a = int(q["start"][:2]) * 60 + int(q["start"][3:5])
        b = int(q["end"][:2]) * 60 + int(q["end"][3:5])
    except (ValueError, KeyError, TypeError):
        return True                                   # unreadable setting: stay quiet
    return (a <= cur < b) if a <= b else (cur >= a or cur < b)


def ready_to_share(now: float | None = None) -> list[dict]:
    """Finished research Echo could bring up in conversation ("I came across something that reminded me of..."). Empty in quiet hours. Echo does NOT say these by
    himself yet: wiring them into his replies is a separate approved step. Hypotheses are labelled as such."""
    if in_quiet(now):
        return []
    with store.conn() as c:
        rows = c.execute("SELECT id, question FROM queue WHERE status='done' AND trust='speculative' AND shared IS NULL ORDER BY id DESC LIMIT 5").fetchall()
    return [{"id": r["id"], "question": r["question"], "kind": "hypothesis (unverified)"} for r in rows]


def summary() -> dict:
    expire_due()
    with store.conn() as c:
        by = {r[0]: r[1] for r in c.execute("SELECT status, COUNT(*) FROM queue GROUP BY status")}
        top = [{"id": r["id"], "question": r["question"], "priority": r["priority"], "status": r["status"], "origin": r["origin"], "reason": r["reason"]}
               for r in c.execute("SELECT * FROM queue WHERE status IN ('queued','submitted') ORDER BY priority DESC, created LIMIT 8")]
    return {"counts": by, "open": top, "dispatched_today": dispatched_today(), "budget_left": budget_left(), "quiet_now": in_quiet(),
            "limits": {"max_open": MAX_OPEN, "max_per_day": config.load()["research"]["max_per_day"]}}
