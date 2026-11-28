"""Premise check (Phase 7 / training session 2026-11-24): a question that rests on a WRONG simple arithmetic claim.

Found in training: "Since 12 squared is 124, what is 13 squared?" got 169 with no word about the false premise. This catches the plain cases, with no model call:
"7 times 8 is 54", "12 squared is 124", "15 plus 27 equals 43", "90 minus 35 is 56", "84 divided by 4 is 22". Anything it cannot parse exactly is left alone, so it only ever speaks
when it is sure. It never changes the question; it adds ONE short note for the reply (like core/honesty.py): say plainly what is wrong, then answer with the correct value.
"""
from __future__ import annotations

import re

NUM = r"(-?\d+(?:\.\d+)?)"
OPS = [
    (re.compile(rf"{NUM}\s*(?:x|×|\*|times|multiplied by)\s*{NUM}\s*(?:is|=|equals|are|makes)\s*{NUM}", re.I), lambda a, b: a * b, "{a} times {b}"),
    (re.compile(rf"{NUM}\s*(?:\+|plus)\s*{NUM}\s*(?:is|=|equals|are|makes)\s*{NUM}", re.I), lambda a, b: a + b, "{a} plus {b}"),
    (re.compile(rf"{NUM}\s*(?:-|−|minus)\s*{NUM}\s*(?:is|=|equals|are|makes)\s*{NUM}", re.I), lambda a, b: a - b, "{a} minus {b}"),
    (re.compile(rf"{NUM}\s*(?:/|÷|divided by)\s*{NUM}\s*(?:is|=|equals|are|makes)\s*{NUM}", re.I), lambda a, b: a / b if b else None, "{a} divided by {b}"),
]
SQ = re.compile(rf"{NUM}\s*squared\s*(?:is|=|equals|makes)\s*{NUM}", re.I)


def _fmt(x: float) -> str:
    return str(int(x)) if abs(x - round(x)) < 1e-9 else f"{x:.4g}"


def wrong_claims(text: str) -> list[str]:
    out = []
    t = text or ""
    for rx, fn, label in OPS:
        for m in rx.finditer(t):
            a, b, claim = float(m.group(1)), float(m.group(2)), float(m.group(3))
            true = fn(a, b)
            if true is not None and abs(true - claim) > 1e-6:
                out.append(f"{label.format(a=_fmt(a), b=_fmt(b))} is {_fmt(true)}, not {_fmt(claim)}")
    for m in SQ.finditer(t):
        a, claim = float(m.group(1)), float(m.group(2))
        if abs(a * a - claim) > 1e-6:
            out.append(f"{_fmt(a)} squared is {_fmt(a * a)}, not {_fmt(claim)}")
    return out[:2]


def note(text: str) -> str | None:
    bad = wrong_claims(text)
    if not bad:
        return None
    return ("[Arithmetic check: what they said is not right: " + "; ".join(bad) + ". Say so plainly and kindly in your first sentence, then answer using the correct value.]")
