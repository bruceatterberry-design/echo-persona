"""Metacognitive monitor, turn checks (Phase 7, 2026-11-24): topic transitions, questions Echo could not answer from memory, retrieval misses and reasoning-failure signals.

The conversation measures in evolve/convo.py cover HOW Echo talks (repetition, openers, length). These cover how the conversation GOES, from the per-turn trace records in
data/workspace.sqlite (labels, ids and counts only: no words are read). Plain counting, no model, nothing written to Echo's memory, the loved one's turns left out. Honest limits:
each is a PROXY with a stated definition, not a verdict on whether Echo was right.

  topic        thread changes per 100 turns and how many were a return to a thread seen in the previous 12 turns (a deliberate return is healthy; many fresh threads is not)
  retrieval    memory questions where retrieval found no memory at all (possible miss: the answer may simply not exist)
  knowledge    questions Echo labelled "unknown" (asked about something he was never told)
  reasoning    times the PERSON had to correct Echo on the very next turn (a failure proxy) and how often the built-in checks fired (premise, honesty, correction, hedge)
  ambiguity    messages whose reference EDIM could not resolve
A daily record is kept (counts only) so the trend shows. Registered as a routine (every 24 h) with the orchestrator.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .. import audit, paths
from . import tasks

CHECK_HINTS = ("premise_note", "honesty_note", "correction_check", "precision_hedge", "lean_check", "date_check")
RETURN_WINDOW = 12
MIN_TURNS = 30
KEEP_DAYS = 60


def _intent(r: dict) -> str:
    ints = (r.get("dialogue") or {}).get("intents") or []
    first = ints[0] if ints else None
    return first.get("type") if isinstance(first, dict) else (first or "")


def measure(records: list[dict]) -> dict:
    """records: per-turn trace dicts, oldest first (as stored in data/workspace.sqlite). the loved one's turns are skipped."""
    recs = [r for r in records if r.get("speaker") != "loved_one"]
    n = len(recs)
    seen: list[str] = []
    transitions = returns = 0
    last = None
    for r in recs:
        t = (r.get("dialogue") or {}).get("thread")
        if t is None:
            continue
        if last is not None and t != last:
            transitions += 1
            if t in seen[-RETURN_WINDOW:]:
                returns += 1
        seen.append(t)
        last = t
    memq = [r for r in recs if (r.get("plan") or {}).get("kind") == "memory"]
    corrected = sum(1 for a, b in zip(recs, recs[1:]) if _intent(b) == "correction")
    fired = {h: sum(1 for r in recs if h in (r.get("hints") or [])) for h in CHECK_HINTS}
    return {"turns": n, "enough": n >= MIN_TURNS,
            "topic": {"threads": len(set(seen)), "transitions": transitions, "returns": returns, "transitions_per_100": round(100 * transitions / n, 1) if n else None},
            "retrieval": {"memory_questions": len(memq), "no_memory_found": sum(1 for r in memq if not r.get("memory_ids")),
                          "rate": round(sum(1 for r in memq if not r.get("memory_ids")) / len(memq), 3) if memq else None},
            "knowledge": {"asked_and_unknown": sum(1 for r in recs if (r.get("grounding") or {}).get("label") == "unknown")},
            "reasoning": {"corrected_by_person": corrected, "checks_fired": {k: v for k, v in fired.items() if v}},
            "ambiguity": {"unresolved_references": sum(int((r.get("dialogue") or {}).get("ambiguous") or 0) for r in recs)}}


def load(root: Path | None = None, days: float = 14, now: float | None = None) -> list[dict]:
    db = (root or paths.ROOT) / "data" / "workspace.sqlite"
    now = now or time.time()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
    try:
        return [json.loads(rec) for (rec,) in con.execute("SELECT record FROM turns WHERE started > ? ORDER BY started", (now - days * 86400,))]
    finally:
        con.close()


def report(root: Path | None = None, now: float | None = None) -> dict:
    """The latest 14 days against the 14 before: counts and rates, with 'not enough turns' said where true. Never raises."""
    now = now or time.time()
    try:
        recs = load(root, 28, now)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": type(e).__name__}
    cut = now - 14 * 86400
    # records carry their start time as 'started'
    cur = measure([r for r in recs if r.get("started", 0) > cut])
    prev = measure([r for r in recs if r.get("started", 0) <= cut])
    return {"ok": True, "latest_14_days": cur, "previous_14_days": prev, "note": "Proxies with stated definitions; counts only. Nothing here changes how Echo answers."}


def snapshot(root: Path | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    rep = report(root, now)
    if not rep.get("ok"):
        return rep
    folder = paths.DATA / "metacog"
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / (time.strftime("%Y%m%d", time.localtime(now)) + ".json")
    f.write_text(json.dumps({"at": now, **rep["latest_14_days"]}))
    for old in sorted(folder.glob("*.json"))[:-KEEP_DAYS]:
        old.unlink(missing_ok=True)
    audit.log("metacog.turn_checks", turns=rep["latest_14_days"]["turns"], transitions=rep["latest_14_days"]["topic"]["transitions"])
    return {"ok": True, "turns": rep["latest_14_days"]["turns"], "file": f.name}


def _handler(ctx) -> dict:
    r = snapshot()
    if not r.get("ok"):      # no trace database yet (a fresh install, a test folder): nothing to count is not a failure
        return {"ok": True, "skipped": "no turn traces to read: " + str(r.get("error", ""))}
    return r


tasks.register(tasks.Handler("turn_checks", _handler, priority=3, needs_model=False, timeout_s=60, expected_s=2, doc="Counts topic transitions, unknown questions, retrieval misses and correction signals from the turn traces; changes nothing else."))
