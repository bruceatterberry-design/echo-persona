"""Questions from Echo's dreams (the owner, 2026-11-04: "dreaming is about refinement, clearing out the unknown variables").

The Dream Bridge (separate service, ~/Echo-dream/dream_bridge, bridge/autodecide.py) lets Echo's own model review
each dream "question"; ones he agrees are real gaps are reworded as one friendly question into the bridge's
data/dream-bridge/proposals.sqlite, table dream_questions. Here we only READ that table, so curiosity can ask them:
same rules as every curiosity question (the owner's voice only, rate-limited, answer -> suggestion on My memories,
nothing kept without review). Missing file/table = no dream questions.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "dream-bridge" / "proposals.sqlite"
PREFIX = "dream:"


def questions(db: Path | None = None, limit: int = 5) -> list[dict]:
    p = db or DB
    if not p.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=1)
        try:
            rows = con.execute("SELECT proposal_id, text FROM dream_questions ORDER BY queued LIMIT ?", (limit * 4,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    return [{"id": PREFIX + pid, "text": text, "period": None, "source": "dream"} for pid, text in rows if text][:limit * 4]


# ---- 2026-11-12 (the owner): "He needs to show me a related picture and explain the memories in detail so they are not just
# vague examples." Dream questions come with the dream engine's own labels ("like in memory:223 and memory:225"); the owner
# can't see memory numbers, so Echo asked about things he had no way to know. Now each label is replaced by the real
# memory: its description goes into the hint (to retell in detail) and its photo goes on screen with the question. ----
import re

REF = re.compile(r"\[?\bmemory[: ]\s*(\d+)\]?", re.I)
_SHOWS = re.compile(r"What the photo shows:\s*(.+)$", re.I | re.S)
_TAKEN = re.compile(r"Taken on (\d{1,2} \w+ \d{4})")


def _sha(source: str | None) -> str | None:
    s = source or ""
    return s[6:] if s.startswith("photo:") and re.fullmatch(r"[0-9a-f]{16}", s[6:]) else None


def _detail(content: str) -> str:
    """One memory as plain words for Echo to retell: the date it was taken (if known) and what it shows, in full."""
    m = _TAKEN.search(content)
    when = ""
    if m:
        try:
            import time as _t
            when = "taken in " + _t.strftime("%B %Y", _t.strptime(m[1], "%d %B %Y")) + ": "
        except ValueError:
            when = ""
    s = _SHOWS.search(content)
    body = (s[1] if s else content).strip()
    body = re.sub(r"^This (?:photo|image|picture) (?:shows|captures|features|depicts)\s+", "", body, flags=re.I)
    return when + body


def plain(q: dict, store) -> dict:
    """The question with memory numbers made real. Adds "intro" (what each memory is, in detail), "photo_shas" (best
    first) and rewords "like in memory:223 and memory:225" to "like in those photos". Unknown ids are dropped, never
    guessed. Questions without memory numbers come back unchanged."""
    text = re.sub(r"^\s*Question to explore:\s*", "", q.get("text", ""))
    ids = list(dict.fromkeys(int(i) for i in REF.findall(text)))
    if not ids:
        return q | {"text": text}
    found = []
    for i in ids:
        r = store.db.execute("SELECT content, source FROM memories WHERE id = ? AND hidden IS NULL", (i,)).fetchone()
        if r:
            found.append((i, r[0], _sha(r[1])))
    if not found:   # nothing real behind the numbers: drop them rather than say "memory 223"
        return q | {"text": re.sub(r"\s*,?\s*like in (?:\[?memory[: ]\s*\d+\]?(?:,?\s*(?:and\s+)?)?)+", "", text, flags=re.I)}
    shas = [s for _, _, s in found if s]
    word = "photo" if shas and len(shas) == len(found) else "memory"
    noun = {1: f"that {word}", 2: f"those two {word}s"}.get(len(found), f"those {word}s")
    new = re.sub(r"like in (?:\[?memory[: ]\s*\d+\]?(?:,?\s*(?:and\s+)?)?)+", f"like in {noun}", text, flags=re.I)
    new = REF.sub(noun, new)
    ordinal = ["first", "second", "third", "fourth", "fifth"]
    parts = [f"{'The ' + ordinal[k] if len(found) > 1 and k < 5 else 'It'} is {_detail(c)}" for k, (_, c, _) in enumerate(found[:5])]
    return q | {"text": new, "intro": " ".join(parts), "photo_shas": shas}
