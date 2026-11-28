"""Dialogue state manager, durable unresolved questions (Phase 7, 2026-11-24): what Echo has been asked or is waiting on and has not resolved, kept across restarts.

No competing store: this is a READ-ONLY unified view over the stores that already persist this (so it survives restarts exactly as they do):
  gap        questions Echo could not answer from memory (data/learning.sqlite, memory/gaps.py), most asked first
  waiting    goals of kind 'waiting' or 'follow_up' that are still open (data/goals.sqlite, core/goals.py)
  dream      questions from Echo's dreams he agreed to ask (data/dream-bridge/proposals.sqlite, memory/dreamq.py)
Each item: kind, id, a short clipped text, how often asked / how long open, when last seen. the loved one's items and anything private are left out. Nothing is written, answered or closed from here.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from core import privacy

from . import paths

CLIP = 110
OWNERS = ("owner", "echo", "someone", "shared", "")
WAITING_KINDS = ("waiting", "follow_up", "followup")


def _ro(p: Path):
    c = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2)
    c.row_factory = sqlite3.Row
    return c


def _clip(t: str) -> str:
    t = " ".join(str(t or "").split())
    return t if len(t) <= CLIP else t[:CLIP - 1].rstrip() + "…"


def collect(root: Path | None = None, now: float | None = None, limit: int = 12) -> dict:
    root = root or paths.ROOT
    now = now or time.time()
    items: list[dict] = []
    try:
        with _ro(root / "data" / "learning.sqlite") as c:
            for r in c.execute("SELECT id, kind, question, count, first, last, askers FROM gaps WHERE status='open' ORDER BY count DESC, last DESC LIMIT 60"):
                askers = [a.strip().lower() for a in (r["askers"] or "").split(",") if a.strip()]
                if askers and all(a == "loved_one" for a in askers) or privacy.is_private(r["question"]):
                    continue
                items.append({"kind": "gap", "id": r["id"], "text": _clip(r["question"]), "times": r["count"], "open_days": round((now - r["first"]) / 86400, 1), "last": r["last"]})
    except (sqlite3.Error, OSError):
        pass
    try:
        with _ro(root / "data" / "goals.sqlite") as c:
            q = ",".join("?" * len(WAITING_KINDS))
            for r in c.execute(f"SELECT id, kind, who, phrase, created, last_mentioned FROM goals WHERE status='open' AND kind IN ({q}) ORDER BY last_mentioned DESC LIMIT 40", WAITING_KINDS):
                if r["who"] not in OWNERS or privacy.is_private(r["phrase"]):
                    continue
                items.append({"kind": "waiting", "id": r["id"], "text": _clip(r["phrase"]), "times": None, "open_days": round((now - r["created"]) / 86400, 1), "last": r["last_mentioned"]})
    except (sqlite3.Error, OSError):
        pass
    try:
        with _ro(root / "data" / "dream-bridge" / "proposals.sqlite") as c:
            for r in c.execute("SELECT proposal_id, text, queued FROM dream_questions ORDER BY queued LIMIT 20"):
                if not privacy.is_private(r["text"]):
                    items.append({"kind": "dream", "id": r["proposal_id"], "text": _clip(r["text"]), "times": None, "open_days": round((now - r["queued"]) / 86400, 1), "last": r["queued"]})
    except (sqlite3.Error, OSError):
        pass
    counts = {k: sum(1 for i in items if i["kind"] == k) for k in ("gap", "waiting", "dream")}
    items.sort(key=lambda i: (-(i["times"] or 0), -i["open_days"]))
    oldest = max((i["open_days"] for i in items), default=None)
    return {"counts": counts, "total": len(items), "oldest_open_days": oldest, "items": items[:limit],
            "note": "A read-only view of stores that already persist: nothing is written, answered or closed from here."}
