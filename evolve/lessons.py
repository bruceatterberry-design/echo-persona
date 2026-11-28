"""Closing the loop (the owner, 2026-11-13: "let the conversation monitor's findings adjust his reply rules, with your approval").
Echo ALREADY has reply rules: "lessons" (data/lessons.json -> his system prompt) and core/development.py, which measures whether each lesson works. This module only
connects the two ends, with the owner in the middle:
  suggest()  measured conversation problems (evolve/convo.py) + the existing lessons' verdicts (core/development.py) -> a lesson PROPOSAL, only where the problem is over its
             threshold AND no lesson already covers it with a "working" verdict. Text is short (<= 200 chars), written from fixed templates, never by a model.
  apply()    the owner approved the proposal (PIN, evolve/proposals.py) -> after a second PIN check the lesson is added through Echo's own trainer (the server passes the function in).
             Echo Evolve cannot add a lesson by itself; it can be switched off like any lesson (active: false), which is the rollback.
  followup() later: the same measure now vs when the lesson was proposed, next to development.py's own verdict for that lesson."""
from __future__ import annotations

import json
import time

from . import audit, convo, paths, pin, store

# measure -> (existing-lesson phrase that already covers it, new lesson text)
TEMPLATES = {
    "acknowledgment_openers": ("filler", "I don't start a reply with a filler like \"Sure\", \"Of course\" or \"Got it\". I just answer."),
    "opener_reuse": ("vary how I begin", "I don't start two replies in a row with the same first few words; I begin differently each time."),
    "near_duplicates": ("never repeat", "If a reply would be nearly the same as one I just gave, I say something new or keep it very short."),
    "long_reply_to_short_message": ("match my length", "A very short message from them gets a short reply, a sentence or two."),
}


def _lessons(root=None) -> list[dict]:
    try:
        return json.loads(((root or paths.ROOT) / "data" / "lessons.json").read_text()).get("lessons", [])
    except (OSError, ValueError):
        return []


def _verdicts(root=None) -> dict[int, str]:
    try:
        from core import development
        from . import ro
        db = ro.open_ro((root or paths.ROOT) / "data" / "memory.sqlite")
        try:
            turns = [dict(r) for r in db.execute("SELECT role, content, ts FROM turns ORDER BY id")]
        finally:
            db.close()
        rep = development.report(_lessons(root), turns)
        return {l["id"]: l.get("verdict", "?") for l in rep.get("lessons", [])}
    except Exception:  # noqa: BLE001
        return {}


def suggest(metrics: dict, root=None) -> list[dict]:
    if not metrics.get("enough"):
        return []
    lessons, verdicts = _lessons(root), _verdicts(root)
    out = []
    for key, (phrase, text) in TEMPLATES.items():
        lim = convo.THRESHOLDS.get(key)
        val = metrics.get(key)
        if lim is None or val is None or val <= lim:
            continue
        covering = [l for l in lessons if l.get("active", True) and phrase in l.get("text", "").lower()]
        if any(verdicts.get(l["id"]) == "working" for l in covering) and key != "opener_reuse":
            continue                          # the lesson already exists and is measurably working: don't add noise to the prompt
        if any(l.get("text") == text for l in lessons):
            continue
        out.append({"title": f"Lesson: {text[:60]}", "problem": f"{key} = {val:.0%} over {metrics['replies']} replies (limit {lim:.0%}). Existing lessons that touch it: "
                    + (", ".join(f"#{l['id']} ({verdicts.get(l['id'], '?')})" for l in covering) or "none") + ".",
                    "solution": f"Add this reply rule to Echo's lessons: \"{text}\" (about {len(text) // 4 + 1} more prompt tokens, one re-read of the prompt).", "files": ["data/lessons.json (through Echo's trainer)"], "deps": [],
                    "benefits": "Measurably less repetition, checked afterwards by core/development.py and evolve/convo.py.",
                    "risks": "Changes Echo's instructions. Announcements like \"You are watching...\" are a feature and may still repeat. A lesson can be switched off any time.",
                    "benchmark": json.dumps({"measure": key, "value": val, "limit": lim, "replies": metrics["replies"], "lesson_text": text, "at": round(time.time())}),
                    "rollback": "Set the lesson's active flag to false (Train Echo panel / data/lessons.json); no restart needed beyond the usual prompt re-read.", "risk_class": "lesson"})
    return out


def apply(proposal_id: int, pin_code: str, lesson_adder) -> dict:
    """Approved lesson proposal + PIN -> the lesson goes in through Echo's trainer (lesson_adder(text, source) -> lesson id)."""
    if not pin.verify(pin_code):
        return {"ok": False, "why": "pin refused"}
    with store.conn() as c:
        p = c.execute("SELECT status, risk_class, benchmark FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        if not p or p["risk_class"] != "lesson" or p["status"] != "approved":
            return {"ok": False, "why": "needs an approved lesson proposal"}
        try:
            text = json.loads(p["benchmark"])["lesson_text"]
        except (ValueError, KeyError, TypeError):
            return {"ok": False, "why": "the proposal has no lesson text"}
        if text not in {t for _k, (_p, t) in TEMPLATES.items()}:
            return {"ok": False, "why": "only the fixed lesson templates can be added from here"}
        lid = lesson_adder(text, f"evolve-proposal-{proposal_id}")
        c.execute("UPDATE proposals SET status='applied' WHERE id=?", (proposal_id,))
    audit.log("lesson.added", actor="owner", proposal=proposal_id, lesson=lid)
    store.add_history("optimization", f"lesson #{lid} added to Echo's reply rules (proposal {proposal_id})", source="owner")
    return {"ok": True, "lesson_id": lid, "undo": "set this lesson's active flag to false"}


def followup(proposal_id: int, root=None) -> dict:
    with store.conn() as c:
        p = c.execute("SELECT benchmark, status FROM proposals WHERE id=?", (proposal_id,)).fetchone()
    if not p or p["status"] != "applied":
        return {"ok": False, "why": "not applied"}
    b = json.loads(p["benchmark"])
    turns, timings = convo.load(200, root)
    now = convo.measure(turns, timings)
    after = [r for r in (now.get(b["measure"]),) if r is not None]
    return {"ok": True, "measure": b["measure"], "when_proposed": b["value"], "now": after[0] if after else None, "replies_now": now["replies"],
            "verdict": "better" if after and after[0] < b["value"] - 0.02 else ("worse" if after and after[0] > b["value"] + 0.02 else "no clear change"),
            "note": "also see core/development.py's verdict for this lesson in Train Echo"}
