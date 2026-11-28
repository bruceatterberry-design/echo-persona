"""What is private to the loved one (the owner, 2026-11-12: "Echo should never mention the loved one's students to me ... that work and her students should only be mentioned on the loved one's tablet").

the loved one's school work (her students, IEPs, her classroom, school documents) is hers. Echo may talk about it only when the loved one herself is the one speaking (her tablet).
Three layers: (1) his instructions say so, (2) anything that looks like her school work is kept OUT of what he is shown when anyone else is speaking
(memories, facts, conversation notes, the people pack, older turns), and (3) the shared instructions never carry it at all (they are the same for everyone).
This is a keyword net, not a mind-reader: it catches the way her work is actually talked about; tell Echo if something slips through.
"""
from __future__ import annotations

import re

LOVED_ONE_WORK = re.compile(
    r"\b(?:(?:loved_one'?s|her|my)\s+(?:\w+\s+){0,2}(?:students?|class(?:room)?|pupils?)|IEPs?|IEP\s+goals?|Infinite\s+Campus|FERPA|MSD|teacher\s+portal|"
    r"parent\s+(?:letters?|conferences?)|progress\s+monitoring|visual\s+schedules?|school\s+documents?|classroom|special\s+education)\b", re.I)


def is_private(text: str | None) -> bool:
    """Does this look like the loved one's school work?"""
    return bool(LOVED_ONE_WORK.search(text or ""))


def may_see(text: str | None, speaker: str | None) -> bool:
    """the loved one sees her own work; everyone else (the owner, an unknown voice, the Mac's window) does not."""
    return speaker == "loved_one" or not is_private(text)


def clean_lines(text: str, speaker: str | None = None) -> str:
    """A block of text (the people pack) without the lines that are the loved one's work, unless the loved one is speaking."""
    return "\n".join(l for l in (text or "").split("\n") if may_see(l, speaker))


def clean_window(window: list[dict], speaker: str | None) -> list[dict]:
    """The recent conversation without turns about the loved one's work, unless the loved one is speaking. A removed question takes its answer with it (and the other way round),
    so what is left still reads as a conversation."""
    if speaker == "loved_one":
        return window
    drop: set[int] = set()
    for i, t in enumerate(window):
        if is_private(t.get("content")):
            drop.add(i)
            if t.get("role") == "user" and i + 1 < len(window) and window[i + 1].get("role") == "assistant":
                drop.add(i + 1)
            elif t.get("role") == "assistant" and i > 0 and window[i - 1].get("role") == "user":
                drop.add(i - 1)
    return [t for i, t in enumerate(window) if i not in drop]


# ---- per-person conversation window (11-17 review: whoever talked next could get the last person's private chat in the prompt) ----
PEOPLE = ("owner", "loved_one")


def person_visible(rows: list[dict], current: str | None) -> list[bool]:
    """For each turn (dicts with role and speaker, oldest first): may `current` see it? A reply belongs to whoever asked the question it answers.
    An identified person (the owner or the loved one) sees their own turns and turns nobody could be matched to; the other identified person's turns are hidden.
    An unknown or unmatched speaker sees only turns nobody could be matched to (no identified person's talk)."""
    out, owner = [], None
    for r in rows:
        if r.get("role") == "user":
            owner = r.get("speaker") if r.get("speaker") in PEOPLE else None
        who = owner                                         # an assistant turn follows the user turn it answers
        out.append(who is None or who == current)
    return out


def make_private(path, directory: bool = False) -> None:
    """Owner-only permissions (0700 folder / 0600 file) for private artifacts: training examples, exports, score cards (11-17 review). Best effort; never raises."""
    import os
    try:
        os.chmod(path, 0o700 if directory else 0o600)
    except OSError:
        pass
