"""Barge-in (Phase 5): when someone talks over Echo, Echo's saved reply should be what they actually HEARD, not what he wrote.

The window tells the core how much of the reply had started playing ({"type": "interrupted", "heard": "<text>"}). The core then
  * shortens the stored reply to that text plus a plain marker, so the history is true (the model will not think an unheard question or fact was delivered), and
  * gives the next reply one note: you were cut off here, they did not hear the rest; if they say go on, carry on from there.
Pure functions; the caller does the storing.
"""
from __future__ import annotations

import re

MARK = " [cut off: the person did not hear the rest]"


def heard_part(full: str, heard: str) -> str | None:
    """The heard text, snapped back to a word boundary of the saved reply, or None if nothing was cut (everything heard / nothing usable)."""
    full, heard = (full or "").strip(), re.sub(r"\s+", " ", (heard or "")).strip()
    if not heard or len(heard) < 3:
        return None
    flat = re.sub(r"\s+", " ", full)
    if len(heard) >= len(flat) - 8:
        return None                                       # they heard (almost) all of it
    if flat.startswith(heard):
        cut = len(heard)
    else:                                                 # the window's text can differ in small ways (emoji removed, code left out): match on the first words
        words = heard.split(" ")
        cut = 0
        for i in range(len(words), 0, -1):
            probe = " ".join(words[:i])
            if flat.startswith(probe):
                cut = len(probe); break
        if not cut:
            return None
    return flat[:cut].rstrip()


def stored_text(full: str, heard: str) -> str:
    h = heard_part(full, heard)
    return full if h is None else h + MARK


def note(full: str, heard: str) -> str:
    h = heard_part(full, heard)
    if h is None:
        return ""
    tail = " ".join(h.split()[-12:])
    return (f"[I was cut off while speaking: they heard up to \"…{tail}\" and did not hear the rest. If they ask me to go on or say what I was saying, I carry on "
            "from there (in fresh words, not from the start). If they changed the subject, I follow them and don't bring the rest back.]")
