"""Which short lines does Echo say again and again? The tablet keeps Echo's voice for just those, so they play at once.

Survey of Echo's own past replies (data/memory.sqlite, opened read-only): a sentence that was said at least MIN_COUNT times in the
last DAYS days, 2 to 12 words, no digits or web addresses. Rare lines are never listed, so the tablet never stores them. The list is for
the owner's tablet only (lines like 'Sure thing, the owner' are his). `voice` changes when Echo's voice is changed, telling the tablet to throw its clips away.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIN_COUNT = 3
DAYS = 60
LIMIT = 80
CUES = re.compile(r"[\(\[\*][^\)\]\*]{0,30}[\)\]\*]")     # (smiles) [nods] *laughs*: face only, never spoken
SENT = re.compile(r"[^.!?…]+[.!?…]")


def sentences(text: str) -> list[str]:
    return [" ".join(s.split()) for s in SENT.findall(CUES.sub("", text or ""))]


def good(s: str) -> bool:
    w = s.split()
    return 2 <= len(w) <= 12 and len(s) <= 80 and s[0].isupper() and not re.search(r"\d|https?:|www\.|\.com", s)


def frequent(replies: list[str], min_count: int = MIN_COUNT, limit: int = LIMIT) -> list[str]:
    c: Counter = Counter()
    for r in replies:
        for s in sentences(r):
            if good(s):
                c[s] += 1
    return [s for s, n in c.most_common() if n >= min_count][:limit]


def voice_token(root: Path = ROOT) -> str:
    """Changes when the chosen voice, or its reference recording, changes."""
    try:
        name = json.loads((root / "config" / "voice.json").read_text()).get("reference", "")
    except (OSError, ValueError):
        name = ""
    st = ""
    for base in ("/Volumes/External storage/EchoPersona-Data/derived/voice/refs-v1",):
        try:
            f = Path(base) / f"ref-{name}.wav"
            st = f"{f.stat().st_size}-{int(f.stat().st_mtime)}"
        except OSError:
            pass
    return hashlib.sha1(f"{name}|{st}".encode()).hexdigest()[:12]


def survey(db: Path | None = None, now: float | None = None) -> list[str]:
    db = db or ROOT / "data" / "memory.sqlite"
    since = (now or time.time()) - DAYS * 86400
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        rows = [r[0] for r in c.execute("SELECT content FROM turns WHERE role='assistant' AND ts >= ?", (since,))]
        c.close()
    except sqlite3.Error:
        return []
    return frequent(rows)
