"""Echo's "follow me" (the owner, 2026-11-18): tell Echo "follow me" (or "follow the loved one", "track Jamie") and the outside camera looks for that person's FACE, locks on, and follows them.

Works for the three people Echo is allowed to follow: the owner, the loved one and Jamie (they must have labelled faces in data/faces/faces.sqlite; Jamie has only a couple so far, so she is the hardest to
recognise). This file is the part that understands the command, keeps the request, and decides who a face is; scripts/security_sweep.py does the camera work. Standard library only.

  data/watch/follow.json         the request: {"who": "owner", "since": ts, "until": ts, "by": "owner"}  (one at a time; a new one replaces the old)
  data/watch/follow_status.json  what the camera is doing about it: searching | following | lost | done, which view, when (Echo reads it to answer "are you following me?")
Limits: at most 30 minutes per request (default 10), only these names, never a stranger, stops when asked, and the sweep service stops it on an SOS or when someone else takes the camera.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLLOWABLE = {"owner": "the owner", "loved_one": "the loved one", "Jamie": "Jamie"}
ALIASES = {"owner": "owner", "owner": "owner", "loved_one": "loved_one", "Jamie": "Jamie", "Jamie's": "Jamie"}
DEFAULT_MIN, MAX_MIN = 10, 30
MATCH = 0.40            # a live face must match a labelled face of the person at least this well (photos use 0.40; the camera bar for NAMING is 0.50, see identity_worker.CAM_FACE)
MARGIN = 0.04           # ... and beat every other named person by this much, or it is not a match

_FOLLOW = re.compile(r"\b(?:follow|track)\b(?!\s+(?:the|a|an|this|that|my instructions|along)\b)", re.I)
_STOP = re.compile(r"\b(?:stop|quit|end|cancel|no more|that'?s enough|you can stop)\b[^.?!]{0,30}\b(?:follow\w*|track\w*)\b|\b(?:follow\w*|track\w*)\b[^.?!]{0,20}\b(?:stop|off|enough)\b", re.I)
_NAME = re.compile(r"\b(?:follow|track)\s+(?:the\s+)?(owner|owner|loved_one|Jamie)\b", re.I)
_SELF = re.compile(r"\b(?:follow|track)\s+me\b|\bfollow\s+(?:along|us)\b|\b(?:i'?m|i am|it'?s|this is)\s+(Jamie|loved_one|owner)\b[^.?!]*\b(?:follow|track)\b", re.I)
_MINUTES = re.compile(r"\bfor\s+(?:the next\s+)?(\d{1,2})\s*(?:min|minutes?)\b|\bfor\s+(?:an?\s+)?(hour)\b|\bfor\s+(?:half an hour)\b", re.I)


def parse(text: str, speaker: str | None = None) -> dict | None:
    """{"op": "start", "who": "owner|loved_one|Jamie", "minutes": n} | {"op": "stop"} | {"op": "ask"} (follow me, but who is speaking?) | None (not a follow command)."""
    t = text or ""
    if _STOP.search(t):
        return {"op": "stop"}
    if not _FOLLOW.search(t):
        return None
    m = _MINUTES.search(t)
    minutes = DEFAULT_MIN
    if m:
        minutes = int(m.group(1)) if m.group(1) else 60 if m.group(2) else 30
    minutes = max(1, min(MAX_MIN, minutes))
    n = _NAME.search(t)
    if n and not re.search(r"\bfollow\s+me\b|\btrack\s+me\b", t, re.I):
        return {"op": "start", "who": ALIASES[n.group(1).lower()], "minutes": minutes}
    s = _SELF.search(t)
    if s:
        said = (s.group(1) or "").lower()
        who = ALIASES.get(said) if said else (speaker if speaker in FOLLOWABLE else None)
        return {"op": "start", "who": who, "minutes": minutes} if who else {"op": "ask"}
    return None


def _write(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".f-")
    with os.fdopen(fd, "w") as f:
        json.dump(rec, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _read(path: Path) -> dict:
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def request(root: Path = ROOT) -> dict | None:
    """The active request, or None (none, expired, or stopped)."""
    d = _read(root / "data" / "watch" / "follow.json")
    return d if d.get("who") in FOLLOWABLE and float(d.get("until", 0)) > time.time() else None


def status(root: Path = ROOT) -> dict:
    return _read(root / "data" / "watch" / "follow_status.json")


def set_status(root: Path, **fields) -> None:
    _write(root / "data" / "watch" / "follow_status.json", {**fields, "at": time.time()})


def labelled_faces(who: str, root: Path = ROOT) -> int:
    """How many faces of this person the owner has labelled (0 = Echo cannot recognise them yet)."""
    db = root / "data" / "faces" / "faces.sqlite"
    if not db.is_file():
        return 0
    try:
        c = sqlite3.connect(db, timeout=5)
        n = c.execute("""SELECT COUNT(*) FROM faces f LEFT JOIN people p ON p.id=f.person WHERE f.by='owner' AND f.source IN ('photo','cam_face','seed_owner')
                         AND (lower(p.name)=lower(?) OR (?='owner' AND f.source='seed_owner'))""", (FOLLOWABLE[who], who)).fetchone()[0]
        c.close()
        return int(n)
    except sqlite3.Error:
        return 0


def apply_command(root: Path, speaker: str | None, text: str, now: float | None = None) -> str | None:
    """The reply for a follow command (and the request file it writes), or None if the message isn't one."""
    cmd = parse(text, speaker)
    if cmd is None:
        return None
    now = now or time.time()
    p = root / "data" / "watch"
    if cmd["op"] == "stop":
        cur = request(root)
        if cur:
            _write(p / "follow.json", {**cur, "until": now})
            return "Okay, I've stopped following."
        return "I'm not following anyone right now."
    if cmd["op"] == "ask":
        return "I'd be glad to, but I'm not sure who you are. Say \"follow the owner\", \"follow the loved one\" or \"follow Jamie\"."
    who, mins = cmd["who"], cmd["minutes"]
    n = labelled_faces(who, root)
    if n == 0:
        return f"I don't have any pictures of {FOLLOWABLE[who]}'s face labelled yet, so I wouldn't know who to follow. Name some in the Who is Who page first."
    _write(p / "follow.json", {"who": who, "since": now, "until": now + mins * 60, "by": speaker or who, "id": f"{now:.0f}"})
    set_status(root, state="searching", who=who, view="", since=now)
    weak = f" I only know {FOLLOWABLE[who]}'s face from {n} picture{'s' if n != 1 else ''}, so I may miss {'her' if who != 'owner' else 'you'}." if n < 5 else ""
    me = "you" if (speaker == who) else FOLLOWABLE[who]
    return f"Okay, I'll look for {me} on the outside camera and follow {'you' if me == 'you' else 'them'} for {mins} minute{'s' if mins != 1 else ''}. Say \"stop following\" any time.{weak}"


def decide(sims: dict[str, float], target: str) -> bool:
    """sims: person -> best match of this face against that person's labelled faces. True if the face is the target: well above the bar AND clearly better than anyone else."""
    s = sims.get(target, 0.0)
    others = [v for k, v in sims.items() if k != target]
    return s >= MATCH and (not others or s - max(others) >= MARGIN)


def iou(a, b) -> float:
    ix, iy = max(0.0, min(a[2], b[2]) - max(a[0], b[0])), max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    i = ix * iy
    return i / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i + 1e-9)


def pick_same(prev, boxes, max_shift: float = 0.35, size: tuple[int, int] = (1280, 720)):
    """Among this picture's person boxes, the one that is the same person as the previous box: the best overlap, else the nearest centre if it moved less than `max_shift` of the picture
    width. None = lost."""
    if not boxes:
        return None
    best = max(boxes, key=lambda b: iou(prev, b))
    if iou(prev, best) > 0.15:
        return best
    cx, cy = (prev[0] + prev[2]) / 2, (prev[1] + prev[3]) / 2
    near = min(boxes, key=lambda b: ((b[0] + b[2]) / 2 - cx) ** 2 + ((b[1] + b[3]) / 2 - cy) ** 2)
    d = (((near[0] + near[2]) / 2 - cx) ** 2 + ((near[1] + near[3]) / 2 - cy) ** 2) ** 0.5
    return near if d < max_shift * size[0] else None


def say_status(root: Path = ROOT, now: float | None = None) -> str | None:
    """One sentence about what the camera is doing for a follow request, for Echo's camera note; None if there is no recent request."""
    st = status(root)
    now = now or time.time()
    if not st or now - float(st.get("at", 0)) > 3600:
        return None
    name = FOLLOWABLE.get(st.get("who"), "someone")
    state, view = st.get("state"), str(st.get("view") or "").replace("_", " ")
    ago = max(1, round((now - float(st.get("at", now))) / 60))
    if state == "following":
        return f"I'm following {name} on the \"{view}\" view (last seen {ago} min ago)."
    if state == "searching" and st.get("lost_on"):
        return f"I was following {name} but lost {'her' if name != 'the owner' else 'him'} on the \"{str(st['lost_on']).replace('_', ' ')}\" view, and I'm looking again."
    if state == "searching":
        return f"I'm looking for {name} on the outside camera and haven't found {'them' if name != 'the owner' else 'him'} yet."
    if state == "lost":
        return f"I was following {name} but lost them on the \"{view}\" view {ago} min ago."
    if state == "done":
        return f"My follow request for {name} ended ({st.get('why', 'time was up')})."
    return None
