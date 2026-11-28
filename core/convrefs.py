"""Is this question about something said in THIS conversation (Phase 1)?

"Where is Sam driving from?" and "What is the dog's name?" look like general questions, so Echo searched the web for them and answered
from a short prompt that does not contain the conversation ("The web pages don't mention a specific dog's name"). A question that names
a person, pet or thing the person mentioned in the last few turns is answered from the conversation, not the web.
Pure function: the caller passes the recent texts the person wrote.
"""
from __future__ import annotations

import re

_STOP = set("a an the is are was were do does did of to in on at for about what who whom whose when where why how which tell me you your i my we our us "
            "it its this that these those and or but not no yes be been being have has had can could would should will with from by as if then so "
            "than there here again just please echo name".split())
_WORD = re.compile(r"[A-Za-z][A-Za-z']+")


def _tokens(text: str) -> list[str]:
    return [w.lower().rstrip("'s").strip("'") if w.lower().endswith("'s") else w.lower().strip("'") for w in _WORD.findall(text or "")]


def conversation_bound(text: str, recent_user_texts: list[str], need: int = 1, last_reply: str = "") -> bool:
    """True when the question shares a proper name with, or a possessed noun ("the dog's"), or 2+ content words with the recent things said."""
    if not text or not (recent_user_texts or last_reply):
        return False
    q0 = {w for w in _tokens(text) if w not in _STOP and len(w) > 2}
    if last_reply and re.search(r"\b(?:they|them|their|that|those|it|its|there)(?:'re|'s)?\b", text, re.I) and q0 & {w for w in _tokens(last_reply) if w not in _STOP}:
        return True                                              # "what's the name of the path they're on?" right after Echo talked about a path
    hist_raw = " ".join(recent_user_texts)
    hist = set(_tokens(hist_raw))
    hist_names = {w.lower() for m in re.finditer(r"(?<![.!?]\s)(?<!^)\b([A-Z][a-z]{2,})\b", hist_raw) for w in [m.group(1)]}
    # names said mid-sentence in the history, or any capitalised word after "my/our dog/cat/brother ..."
    hist_names |= {m.group(1).lower() for m in re.finditer(r"\b(?:my|our)\s+\w+\s+([A-Z][a-z]{2,})\b", hist_raw)}
    q = [w for w in _tokens(text) if w not in _STOP and len(w) > 2]
    if any(w in hist_names for w in q):
        return True
    for m in re.finditer(r"\b(?:the|my|our|your)?\s*(\w+)'s\b", text, re.I):          # "the dog's name": a possessed/owned noun said before
        if m.group(1).lower() in hist and m.group(1).lower() not in _STOP:
            return True
    return len({w for w in q if w in hist}) >= max(2, need + 1)


_FIRST = re.compile(r"\b(?:first|very first|earliest|to start|at the start|at the beginning|began with|started with)\b.{0,40}\b(?:told|said|talked|mention\w*|brought up|discuss\w*|about)\b|"
                    r"\b(?:what|where) did we (?:start|begin)\b|\bhow did (?:we|this|today) (?:start|begin)\b", re.I)


def first_things_note(text: str, user_texts: list[str], n: int = 2) -> str:
    """"What was the very first thing I told you today?": models answer with the latest topic. Give the first messages of THIS conversation, in order."""
    if not _FIRST.search(text or "") or not user_texts:
        return ""
    firsts = [" ".join(t.split())[:160] for t in user_texts[:n]]
    return "[The conversation began with these messages, in order: " + " | ".join(f"{i + 1}) {t}" for i, t in enumerate(firsts)) + ". The first thing was the first one.]"
