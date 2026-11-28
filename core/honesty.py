"""Honesty check on action promises (Phase 1).

Echo sometimes says "I'll make sure she gets her greeting", "let me send you a quick message, one moment" when nothing in that turn
sent, changed or looked up anything. The audit sample showed it. This finds such a promise in a finished reply; the caller adds one plain
sentence ONLY if no tool, errand or task actually ran in that turn. Pure functions.
"""
from __future__ import annotations

import re

_PROMISE = re.compile(r"\b(?:i'?ll make sure\b|i'?ll (?:send|text|call|email|get|set|turn|switch|fix|restart|take care of|look into|check on|put|add|schedule|remind)\b|"
                      r"let me (?:send|text|call|email|set|turn|switch|fix|restart|take care of|look into|check on that|get that)\b|"
                      r"(?:let me[^.?!]{0,30}(?:one moment|right away)|i'?ll[^.?!]{0,30}right away|one moment,? (?:please|while)|i'?m on it)\b)", re.I)
_SAFE = re.compile(r"\bi'?ll (?:remember|keep (?:that|it|this) in mind|be here|be right here|think|try)\b|\blet me (?:think|know|see)\b", re.I)
NOTE = "To be straight: I haven't actually done that. Nothing was sent or changed."
_INVENTED = re.compile(r"\bi remember (?:when|the time) we\b|\bwhen we (?:went|were|visited|used to)\b|\bwe (?:went|drove|rode|walked|visited) (?:to|up|out|down)\b", re.I)
INVENTED_NOTE = "To be straight: I haven't been anywhere with you, so that wasn't a real memory."


def invents_shared_past(reply: str) -> bool:
    return bool(_INVENTED.search(reply or ""))


def promises_action(reply: str) -> bool:
    t = reply or ""
    hits = [m for m in _PROMISE.finditer(t)]
    return bool(hits) and not all(_SAFE.search(t[max(0, m.start() - 12):m.end() + 30]) for m in hits)


def correction(reply: str, acted: bool) -> str:
    """"" or the sentence to add: a promise was made and nothing ran this turn."""
    return NOTE if (not acted and promises_action(reply)) else ""


def invented_correction(reply: str, has_memory: bool) -> str:
    """Echo has no body and no outings. "I remember when we went ..." with no remembered note behind it gets one plain sentence."""
    return INVENTED_NOTE if (not has_memory and invents_shared_past(reply)) else ""
