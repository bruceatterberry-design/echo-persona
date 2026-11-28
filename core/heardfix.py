"""Names Echo mishears (2026-11-19, the owner: "Echo mishears"): fixes a heard word that is almost certainly one of the people, pets or places
Echo knows ("Looner" -> "Daisy", "Kosmo" -> "Milo"). Deliberately narrow so it can't damage ordinary speech:
  * only a CAPITALIZED word, 4+ letters, that is NOT an English word (system word list) and NOT already a known name;
  * it must sound nearly the same as exactly one known name (several alike: left alone; names with fewer than 3 consonant sounds are never targets) (same first sound, consonant skeleton within one edit, similar length);
  * names come from Echo's own memory (people, pets, places, organisations that came up at least twice, plus their aliases).
Nothing leaves the Mac; the log only counts fixes (never the words).
"""
from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

_WORDS: set[str] | None = None
_LEX: dict = {"at": 0.0, "names": {}, "skel": {}}
_TOKEN = re.compile(r"[A-Za-z][A-Za-z'’]*")


def _english() -> set[str]:
    global _WORDS
    if _WORDS is None:
        try:
            _WORDS = {w.strip().lower() for w in Path("/usr/share/dict/words").read_text(errors="ignore").splitlines()}
        except OSError:
            _WORDS = set()
    return _WORDS


def skeleton(word: str) -> str:
    """The consonant sounds of a word, spelling differences folded together ("Milo" and "Kosmo" -> "ksm", "Daisy" and "Looner" -> "ln"/"lnr")."""
    w = re.sub(r"[^a-z]", "", word.lower())
    for a, b in (("ph", "f"), ("ck", "k"), ("ch", "k"), ("sh", "x"), ("th", "t"), ("wh", "w"), ("kn", "n"), ("wr", "r"), ("qu", "kw")):
        w = w.replace(a, b)
    w = re.sub(r"[cq]", "k", w).replace("z", "s").replace("x", "ks")
    w = w[:1] + re.sub(r"[aeiouyhw]", "", w[1:])
    return re.sub(r"(.)\1+", r"\1", w)


def _edits(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def lexicon(db: sqlite3.Connection, now: float | None = None) -> dict:
    """{'names': every known single-word name (lowercase), 'fixable': {lowercase name: Name}} — rebuilt every 5 minutes."""
    now = now or time.time()
    if now - _LEX["at"] < 300 and _LEX["names"]:
        return _LEX
    names, fixable = {"echo": "Echo"}, {"echo": "Echo"}
    try:
        rows = db.execute("SELECT id, name, type, mentions FROM entities").fetchall()
        alias = {}
        for eid, a in db.execute("SELECT entity_id, alias FROM aliases"):
            alias.setdefault(eid, []).append(a)
        for r in rows:
            for n in [r[1], *alias.get(r[0], [])]:
                for tok in _TOKEN.findall(n or ""):
                    if len(tok) < 3:
                        continue
                    names[tok.lower()] = tok if tok[0].isupper() else tok.capitalize()
                    if r[2] in ("person", "pet", "place", "org", "self") and (r[3] or 0) >= 2 and len(tok) >= 4 \
                            and len(skeleton(tok)) >= 3 and (tok.lower() not in _english() or r[2] in ("person", "pet")):   # short sound patterns (Daisy, the loved one) match too much
                        fixable[tok.lower()] = tok if tok[0].isupper() else tok.capitalize()
    except sqlite3.Error:
        pass
    _LEX.update(at=now, names=names, fixable=fixable, skel={k: skeleton(k) for k in fixable})
    return _LEX


def fix_heard(text: str, db: sqlite3.Connection) -> tuple[str, int]:
    """(the text with likely-misheard names put right, how many were changed)."""
    eng = _english()
    if not text or not eng:
        return text, 0
    lex = lexicon(db)
    count = 0

    def one(m: re.Match) -> str:
        nonlocal count
        w = m.group(0)
        lw = w.lower().rstrip("'’s") if w.lower().endswith(("'s", "’s")) else w.lower()
        base = w[: len(lw)]
        if len(base) < 4 or not base[0].isupper() or lw in lex["names"] or lw in eng:
            return w
        sk, hits = skeleton(base), []
        if len(sk) < 3:      # too few consonant sounds to tell names apart (Lara/the loved one/Laura)
            return w
        for name, nsk in lex["skel"].items():
            if name[0] != lw[0] and nsk[:1] != sk[:1]:
                continue
            if abs(len(name) - len(lw)) <= 2 and _edits(sk, nsk) <= (1 if min(len(sk), len(nsk)) >= 2 else 0):
                hits.append(name)
        if len(hits) != 1:
            return w
        count += 1
        return lex["fixable"][hits[0]] + w[len(base):]
    return _TOKEN.sub(one, text), count
