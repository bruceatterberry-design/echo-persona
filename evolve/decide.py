"""the owner's decisions from the Echo Evolve screens (tablet or Mac), all with the PIN, all handled by Echo's core BEFORE any plugin code runs (core/plugins.py call_tool),
so the PIN never goes into the plugin's process. One entry point, three kinds of decision:
  candidate  accept | reject   research waiting for the owner. Accept = ONE memory through Echo's own store: status 'inferred' (never confirmed), source evolve:unverified:*,
                               text starting "(Unverified research, not told by the owner)". Reject = closed, nothing stored.
  proposal   approve | reject  an improvement proposal. Approve only MARKS it approved: nothing is changed by approving (patches/lessons have their own further, PIN-gated step).
  lesson     apply             an APPROVED lesson proposal becomes one of Echo's reply rules (fixed texts only, through his trainer; switch it off with its active flag).
  insight    approve | reject  one DREAM insight (memory/insights.py: evaluated by Echo's automatic checks first; approving lets Echo mention it, labelled as a thought, when its memories come up;
                               it never becomes a memory or fact; a snapshot is taken first so it can be rolled back).
  reflect    keep | reject     one of Echo's reflective insights (evolve/orchestrator/reflect.py; keeping changes neither its claim class nor its confidence).
  share      approve | reject | revoke   one sharing request/rule (evolve/sharing.py; the loved one-owned items can never be shared from there).
  operational declare | withdraw   one module's `operational` label (evolve/operational.py): needs every evidence check passing AND this PIN; it reverts by itself if a check starts failing.
  attestation record | retract   something only the owner can confirm (a drill, a test set); PIN-stamped; retract takes it back (the record stays, it stops counting).
  peer     approve | reject   one drafted reply to Peer (evolve/peer.py): approve re-scans it and sends it; nothing is sent without this PIN decision.
  promotion  approve | rollback   a model promotion (evolve/models/migration.py: gates re-checked; only changes Echo's role table, never his configuration).
Every PIN protection applies (5 wrong tries lock it for 15 minutes, doubling), every decision is audit-logged without the PIN, and protected-class proposals can never be approved here."""
from __future__ import annotations

import json
import time

from . import audit, lessons, pin, proposals, store

ACTIONS = {"candidate": ("accept", "reject"), "proposal": ("approve", "reject"), "lesson": ("apply",), "reflect": ("keep", "reject"), "insight": ("approve", "reject"), "share": ("approve", "reject", "revoke"), "peer": ("approve", "reject"), "operational": ("declare", "withdraw"), "attestation": ("record", "retract"), "promotion": ("approve", "rollback")}


def run(kind: str, item_id, action: str, pin_code: str, memory_adder=None, lesson_adder=None, insight_decider=None) -> dict:
    r = _run(kind, item_id, action, pin_code, memory_adder, lesson_adder, insight_decider)
    audit.log("decision", actor="owner (screen)", kind=str(kind)[:12], item=str(item_id)[:10], action=str(action)[:10], ok=bool(r.get("ok")), why=str(r.get("why", ""))[:80])
    return r


def _run(kind: str, item_id, action: str, pin_code: str, memory_adder=None, lesson_adder=None, insight_decider=None) -> dict:
    if action not in ACTIONS.get(kind, ()):
        return {"ok": False, "why": "not an allowed decision"}
    try:
        item_id = int(item_id)
    except (TypeError, ValueError):
        return {"ok": False, "why": "bad item"}
    wait = pin.locked_for()
    if wait:
        audit.log("decision.refused_locked", actor="plugin screen", kind=kind, seconds=wait)
        return {"ok": False, "why": f"PIN locked for {wait // 60 + 1} more minutes after too many wrong tries", "locked_for_s": wait}
    if not (isinstance(pin_code, str) and pin_code.isdigit() and 4 <= len(pin_code) <= 12):
        return {"ok": False, "why": "enter your 4-digit PIN"}
    if kind == "proposal":
        r = proposals.decide(item_id, action == "approve", pin_code, by="owner (screen)")
        if not r["ok"] and "pin" in r["why"]:
            r["why"] = _wrong()
        return r
    if kind in ("operational", "attestation"):
        from . import operational
        try:
            if kind == "operational":
                m = operational.MODULE_IDS[item_id - 1]
                r = operational.declare(m, pin_code, by="owner (screen)") if action == "declare" else operational.withdraw(m, pin_code, by="owner (screen)")
            else:
                m, k = operational.attest_keys()[item_id - 1]
                r = (operational.attest(m, k, "recorded from the screen", pin_code, by="owner (screen)") if action == "record"
                     else operational.retract(m, k, pin_code, by="owner (screen)"))
        except IndexError:
            return {"ok": False, "why": "bad item"}
        if not r.get("ok") and "pin" in str(r.get("why", "")).lower():
            r["why"] = _wrong()
        operational._cache["v"] = None
        return r
    if kind == "peer":
        from . import peer
        r = peer.decide(item_id, action == "approve", pin_code, peer.default_carrier(), by="owner (screen)")
        if not r.get("ok") and "pin" in str(r.get("why", "")).lower():
            r["why"] = _wrong()
        return r
    if kind in ("reflect", "share", "promotion"):
        from . import sharing
        from .models import migration
        from .orchestrator import reflect
        if kind == "reflect":
            r = reflect.review(item_id, action == "keep", pin_code, by="owner (screen)")
        elif kind == "share":
            r = sharing.revoke(item_id, pin_code, by="owner (screen)") if action == "revoke" else sharing.decide(item_id, action == "approve", pin_code, by="owner (screen)")
        elif action == "approve":
            r = migration.approve(item_id, pin_code, by="owner (screen)")
        else:
            r = migration.rollback(item_id, "rolled back from the screen", pin_code, by="owner (screen)")
        if not r.get("ok") and "pin" in str(r.get("why", "")).lower():
            r["why"] = _wrong()
        return r
    if kind == "insight":
        if insight_decider is None:
            return {"ok": False, "why": "Echo's insights are not reachable from here"}
        if not pin.verify(pin_code):
            return {"ok": False, "why": _wrong()}
        return insight_decider(item_id, action)
    if kind == "lesson":
        if lesson_adder is None:
            return {"ok": False, "why": "Echo's lessons are not reachable from here"}
        r = lessons.apply(item_id, pin_code, lesson_adder)
        if not r["ok"] and "pin" in r["why"]:
            r["why"] = _wrong()
        return r
    # candidate
    if not pin.verify(pin_code):
        return {"ok": False, "why": _wrong()}
    with store.conn() as c:
        r = c.execute("SELECT * FROM candidates WHERE id=?", (item_id,)).fetchone()
        if not r or r["status"] != "awaiting_owner":
            return {"ok": False, "why": "no such candidate, or already decided"}
        if action == "reject":
            c.execute("UPDATE candidates SET status='rejected', decided=? WHERE id=?", (time.time(), item_id))
            audit.log("candidate.rejected", actor="owner (screen)", candidate=item_id)
            return {"ok": True, "status": "rejected"}
        if memory_adder is None:
            return {"ok": False, "why": "memory is not reachable from here"}
        prov = json.loads(r["provenance"] or "{}")
        try:
            mid = memory_adder("(Unverified research, not told by the owner) " + r["text"], min(0.6, float(prov.get("confidence", 0.5))),
                               "evolve:unverified:" + ",".join(prov.get("providers") or [prov.get("tower", "tower")])[:120])
        except Exception as e:  # noqa: BLE001
            audit.log("decision.error", actor="owner (screen)", kind="candidate", candidate=item_id, error=type(e).__name__, detail=str(e)[:120])
            return {"ok": False, "why": f"saving to memory failed ({type(e).__name__}: {str(e)[:80]}); nothing was changed"}
        c.execute("UPDATE candidates SET status='accepted', decided=? WHERE id=?", (time.time(), item_id))
    audit.log("candidate.accepted", actor="owner (screen)", candidate=item_id, memory=mid)
    store.add_history("memory", f"accepted unverified research into memory #{mid}", source="owner")
    return {"ok": True, "status": "accepted", "memory_id": mid, "note": "saved as an unverified idea, not a fact"}


def _wrong() -> str:
    left = max(0, pin.TRIES - pin._load().get("fails", 0))
    return "wrong PIN" + (f" ({left} tries left before a 15-minute lock)" if left else " (locked for 15 minutes)")


def waiting() -> dict:
    """What is waiting for the owner, for the screens: pending proposals and research candidates (text and labels only)."""
    with store.conn() as c:
        cands = [{"id": r["id"], "text": r["text"][:400], "trust": r["trust"], "providers": (json.loads(r["provenance"] or "{}").get("providers") or ["tower"]) if r["provenance"] else [],
                  "created": r["created"]} for r in c.execute("SELECT * FROM candidates WHERE status='awaiting_owner' ORDER BY id DESC LIMIT 20")]
        props = [{"id": r["id"], "title": r["title"], "problem": (r["problem"] or "")[:300], "solution": (r["solution"] or "")[:300], "risk_class": r["risk_class"], "status": r["status"]}
                 for r in c.execute("SELECT * FROM proposals WHERE status IN ('pending','approved') AND NOT (status='approved' AND risk_class!='lesson') ORDER BY id DESC LIMIT 20")]
    return {"candidates": cands, "proposals": props}
