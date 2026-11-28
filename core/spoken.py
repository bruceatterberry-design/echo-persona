"""The spoken layer (2026-11-19, the owner): between the dialogue controller (EDIM) and Echo's voice.

The text of a reply is what Echo WRITES; this decides how it is SAID. EDIM already knows what kind of message came in (emotion, humour, a correction, a request,
a goodbye...) and every reply carries an expression (smiling, thoughtful, sad...). Vui Nano, Echo's second voice (tts_vui/service.py), can act out a few
non-word sounds from inline tags: [breath] [hesitate] [laugh] [sigh]. This module puts a tag in only where the moment calls for it, in the rules below, and nothing else:
it never changes a word of the reply, and `strip_tags` removes every tag again for a voice that can't act them out (the old Qwen voice, or a fallback).

One place serves all three listeners, because the Mac window, the tablets over Tailscale and phone calls all reach the voice through the core's /api/tts*:
  channel "window" / "tablet": full range;   channel "call": [breath] and [hesitate] only, at most one per reply (no laughing or sighing at someone on a phone).
Rules (deterministic: the same words always get the same decision, so it is testable):
  * never when the person is upset (EDIM intent emotion): then at most one soft [sigh] at the start, never a laugh;  never for a correction, a request or a goodbye;
  * [hesitate] opens a reply that is thoughtful (expression thoughtful/bewildered, or EDIM speculate) and has at least 4 words, about half the time;
  * [laugh] only when the person was joking (EDIM humor) and the reply is smiling/joyful, about half the time;
  * [sigh] only for a sad/concerned reply to a sad message;
  * [breath] between two chunks of a long reply (14+ words), about one time in three, never right after another tag;
  * at most two tags per reply.
Spoken fillers (the owner, 2026-11-19: "natural Ahs and Umms, Well..."): with fillers on, a real filler WORD is spoken before the reply or a long chunk now and then
("Um,", "Uh,", "Ah,", "Well,", "Hmm,", "Oh,", "So,", "You know,"), chosen by the tone: thinking replies get "Hmm," / "Um," / "Well..." / "Let me see,"; cheerful ones "Ah," / "Oh," /
"Well,"; sad ones a soft "Oh,". About one reply in three at most (one in six on a phone call, and only "Well," / "So,"), never twice in a row, never for a correction, a
request or a goodbye, never when the reply already starts with one. A filler counts as the hesitation, so it replaces [hesitate]. It is only SPOKEN: the words on the screen
are exactly what Echo wrote.
"""
from __future__ import annotations

import re
import time
import zlib

FILLER_START = re.compile(r"^\W*(?:um+|uh+|ah+|oh+|hmm+|well|so|er|you know|i mean|let me see|let me think)\b", re.I)
TAG = re.compile(r"\[(?:breath|hesitate|laugh|sigh|tut|mouthnoise|overlap)\]\s*", re.I)
_CALM_NEVER = {"correction", "request", "closing", "clarify"}
_CALL_ALLOWED = {"[breath]", "[hesitate]"}
MAX_TAGS = 2
CTX_TTL_S = 90

ctx: dict = {"at": 0.0, "expr": "neutral", "intents": frozenset(), "chunks": 0, "tags": 0, "last_tagged": False, "fillers": 0, "last_filler": False}


def begin_reply(expr: str = "neutral", intents=()) -> None:
    """A new reply is starting to be written: remember its tone for the voice (called by the server; the listeners don't have to send anything)."""
    ctx.update(at=time.time(), expr=expr or "neutral", intents=frozenset(intents or ()), chunks=0, tags=0, last_tagged=False, fillers=0, last_filler=False)


def set_expression(expr: str) -> None:
    if expr:
        ctx.update(at=time.time(), expr=expr)


_STATES = {"AZ": "Arizona", "AR": "Arkansas", "CA": "California", "FL": "Florida", "GA": "Georgia", "IL": "Illinois", "KS": "Kansas", "KY": "Ohio",
           "MI": "Michigan", "MN": "Minnesota", "NC": "North Carolina", "NY": "New York", "SC": "South Carolina", "TN": "Tennessee", "TX": "Texas",
           "VA": "Virginia", "WV": "West Virginia", "WI": "Wisconsin"}      # only the unambiguous ones: never OK, IN, OR, ME, OH, LA, ID, NE ... (ordinary words and compass points)
_STATE_RX = re.compile(r"(,\s+)(" + "|".join(_STATES) + r")\b(?=[\s.,!?;:]|$)")


def say_states(text: str) -> str:
    """"Riverside, KY" -> "Riverside, Ohio": a place followed by a two-letter state is how a weather report is written, and Vui turned out to read it like one
    (2026-11-19: the reply drifted into a stranger's voice on exactly that sentence). Only after a comma, so words like "OK" or "IN" are never touched."""
    return _STATE_RX.sub(lambda m: m.group(1) + _STATES[m.group(2)], text)


def strip_tags(text: str) -> str:
    return re.sub(r"[ \t]{2,}", " ", TAG.sub("", text or "")).strip()


def _roll(text: str, salt: str, p: float) -> bool:
    return (zlib.crc32((salt + "|" + text).encode()) % 1000) / 1000.0 < p


_FILL_THINK = ("Hmm,", "Um,", "Well...", "Let me see,", "Uh,", "Well,")
_FILL_CHEER = ("Ah,", "Oh,", "Well,", "Ah, well,")
_FILL_SOFT = ("Oh,", "Ah,")
_FILL_PLAIN = ("Well,", "So,", "You know,", "Um,", "Ah,")
_FILL_CALL = ("Well,", "So,")


_SOFT_STARTERS = {"the", "that", "this", "it", "you", "there", "we", "they", "he", "she", "a", "an", "and", "but", "so", "my", "your", "our", "as", "according", "sure", "good",
                  "yes", "no", "okay", "what", "let", "do", "does", "how", "if", "when", "i'll", "i'd", "i've", "i'm", "that's", "it's", "there's", "here", "now", "then", "these",
                  "those", "some", "maybe", "probably", "tonight", "tomorrow", "today", "to", "in", "on", "for", "with", "from"}


def soften(text: str) -> str:
    """After a spoken filler the sentence goes on in lower case ("Hmm, the forecast…"), as people say it. A capital right after "Hmm," made Vui fail completely on one
    forecast sentence (2026-11-19: 23 s of silence). Only common sentence-starting words are lowered, never a name or "I"."""
    first = text.split(" ", 1)[0]
    return first[0].lower() + first[1:] + text[len(first):] if first.lower().strip(",.!?") in _SOFT_STARTERS and first[:1].isupper() else text


def _filler(text: str, expr: str, intents, channel: str, first: bool, s: dict) -> str:
    """A spoken filler for this chunk, or "" (see the module note). Deterministic, so the same words always get the same decision."""
    if s.get("last_filler") or s["fillers"] >= (1 if channel == "call" else 2) or intents & _CALM_NEVER or FILLER_START.match(text) or len(text.split()) < 4:
        return ""
    if first:
        p = 1 / 6 if channel == "call" else 0.34
        pool = (_FILL_CALL if channel == "call" else _FILL_SOFT if "emotion" in intents else _FILL_THINK if expr in ("thoughtful", "bewildered") or "speculate" in intents
                else _FILL_CHEER if expr in ("joy", "smiling") else _FILL_PLAIN)
    else:       # a long later chunk: a small "you know," / "I mean," / "um," that keeps it from sounding read out
        if channel == "call" or "emotion" in intents or len(text.split()) < 16:
            return ""
        p, pool = 0.18, ("You know,", "I mean,", "Um,")
    if not _roll(text, "filler", p):
        return ""
    return pool[zlib.crc32(("pick|" + text).encode()) % len(pool)]


def prepare(text: str, channel: str = "window", state: dict | None = None, fillers: bool = False) -> str:
    """The text to hand to Vui: the words unchanged, with at most a tag or two where the moment calls for it."""
    s = ctx if state is None else state
    text = say_states(strip_tags(text))
    if not text or time.time() - s["at"] > CTX_TTL_S and state is None:        # no reply in progress: a plain read, no tags
        return text
    intents, expr = s["intents"], s["expr"]
    words = len(text.split())
    first, tag = s["chunks"] == 0, ""
    s["chunks"] += 1
    if s["tags"] < MAX_TAGS and not (intents & _CALM_NEVER) and words >= 4:
        if "emotion" in intents:
            if first and expr in ("sad", "concerned") and _roll(text, "sigh", 0.5):
                tag = "[sigh]"
        elif first and "humor" in intents and expr in ("joy", "smiling") and _roll(text, "laugh", 0.5):
            tag = "[laugh]"
        elif first and (expr in ("thoughtful", "bewildered") or "speculate" in intents) and _roll(text, "hesitate", 0.5):
            tag = "[hesitate]"
        elif not first and words >= 14 and not s["last_tagged"] and _roll(text, "breath", 0.34):
            tag = "[breath]"
    if channel == "call" and (tag not in _CALL_ALLOWED or s["tags"] >= 1):
        tag = ""
    word = _filler(text, expr, intents, channel, first, {"last_filler": s.get("last_filler", False), "fillers": s.get("fillers", 0)}) if fillers else ""
    if word and tag == "[hesitate]":
        tag = ""                                        # the spoken filler IS the hesitation
    s["last_tagged"] = bool(tag)
    s["last_filler"] = bool(word)
    if word:
        s["fillers"] = s.get("fillers", 0) + 1
        text = f"{word} {soften(text)}"
    if tag:
        s["tags"] += 1
        return f"{tag} {text}"
    return text
