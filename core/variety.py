"""Variety note (Phase 1): stop Echo's habit of opening and closing replies the same way.

From the last few replies, code finds openers, closing sentences and stock phrases ("I love how...", "Let me know if you need...",
"What do you think about adding...?") that came back 2+ times, and gives the model ONE short note naming them. Like the emoji and
"the owner" guards, it is computed from his own recent text, so it never needs a lesson to stick. Pure functions.
"""
from __future__ import annotations

import re

_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿️]")
CLASSES = {
    "an offer to help at the end (\"Let me know if you need ...\")": re.compile(r"\b(?:let me know if|i'?m here if|if you(?:'d| would)? (?:like|want|need)[^.?!]{0,40}(?:i can|i'?ll|let me)|i can help (?:you )?(?:with|plan))\b", re.I),
    "praising the idea (\"I love/like how ...\")": re.compile(r"\bi (?:really )?(?:love|like) (?:how|that|the way)\b", re.I),
    "a closing \"What do you think about ...?\" question": re.compile(r"\bwhat do you think (?:about|of)\b[^.?!]*\?\s*$", re.I),
    "\"That sounds ...\" as an opener": re.compile(r"^\W*that(?:'s| sounds| is)\b", re.I),
}


def _sentences(t: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", _EMOJI.sub("", t or "").strip()) if s]


def _stem(s: str, n: int = 3) -> str:
    return " ".join(re.findall(r"[a-z']+", s.lower())[:n])


def note(recent_replies: list[str], look: int = 4, min_times: int = 2) -> str:
    """"" when his last replies vary enough; else a one-line note. recent_replies: his replies, oldest first."""
    rep = [r for r in recent_replies if r and r.strip()][-look:]
    if len(rep) < min_times:
        return ""
    found: list[str] = []
    for label, rx in CLASSES.items():
        hits = 0
        for r in rep:
            ss = _sentences(r)
            ends = ss[-1] if ss else ""
            starts = ss[0] if ss else ""
            if rx.search(ends if "end" in label or "closing" in label else starts if "opener" in label else r):
                hits += 1
        if hits >= min_times:
            found.append(label)
    opens = [_stem(_sentences(r)[0]) for r in rep if _sentences(r)]
    for o in {o for o in opens if len(o.split()) >= 2 and opens.count(o) >= min_times}:
        found.append(f'opening with "{o} ..."')
    ends = [_stem(_sentences(r)[-1], 4) for r in rep if _sentences(r)]
    for e in {e for e in ends if len(e.split()) >= 3 and ends.count(e) >= min_times}:
        found.append(f'ending with "{e} ..."')
    if not found:
        return ""
    return ("[Variety: in my last replies I kept " + "; ".join(found[:3]) + ". This time I say it a different way, and when I have answered "
            "I simply stop: no closing offer and no stock question.]")


def speaker_note(prev: str | None, cur: str | None) -> str:
    """When the person talking is not the one who spoke last (or is unknown), say so, so he doesn't carry on the other person's story as if they said it."""
    a, b = (prev or "unknown").lower(), (cur or "unknown").lower()
    if a == b:
        return ""
    who = "someone I haven't identified" if b == "unknown" else b.capitalize()
    before = "someone I hadn't identified" if a == "unknown" else a.capitalize()
    return (f"[Speaker change: the last message came from {before}; this one is from {who}. Anything they said about what they were doing or feeling is about THEM. "
            "I greet them as a new person in the room and don't continue the earlier person's story unless they bring it up.]")
