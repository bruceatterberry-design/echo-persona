"""Long pasted directives (the owner, 2026-11-26). A directive pasted into chat used to be cut at 4,000 characters and answered as small talk
("let's take it step by step") while nothing was done. Now anything over LONG_AT characters is saved whole as a file and Echo gets a short,
honest note: it is saved, a Claude Code session does the work, and he must not say he is starting it."""
from __future__ import annotations

import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "docs" / "directives"
MAX_CHARS = 20000          # the most one message may carry (was 4,000)
LONG_AT = 3500             # above this it is a directive/document, not a chat line


def is_long(text: str) -> bool:
    return len(text) > LONG_AT


def save(text: str, root: Path = ROOT, now: float | None = None) -> Path:
    d = root / "docs" / "directives"
    d.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))
    first = re.sub(r"[^a-z0-9]+", "-", text.strip().splitlines()[0].lower())[:40].strip("-") if text.strip() else ""
    p = d / f"{stamp}-{first or 'directive'}.md"
    p.write_text(text, encoding="utf-8")
    return p


def note(text: str, path: Path) -> str:
    """What Echo's model sees instead of the whole paste."""
    head = " ".join(text.strip().split())[:300]
    return (f"[the owner pasted a long directive ({len(text)} characters). It is saved whole as docs/directives/{path.name}. It begins: \"{head}...\" "
            "I cannot carry out a multi-phase directive from chat. In my reply I say it is saved safely, say in a sentence or two what it asks for, "
            "and say a Claude Code session will do the work and report back. I do not say I am starting, and I do not ask him to repeat it.]")


def prepare(text: str) -> str:
    """The text Echo answers: unchanged for chat, a note for a long directive."""
    if not is_long(text):
        return text
    try:
        return note(text, save(text))
    except OSError:
        return text[:4000]
