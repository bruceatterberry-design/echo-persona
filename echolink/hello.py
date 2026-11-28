"""When the outside camera RECOGNISES the owner, the loved one or Jamie (the owner, 2026-11-19): the CAMERA nods (a small up-and-down tilt, twice) and then the loved one or the owner gets a text for the time of day.
Not Echo's face: the owner does not want the avatar nodding. Jamie gets the nod only (Echo has no number for her).

This module only decides WHEN (a fresh recognition, once per follow request or visit, and not twice within 30 minutes for the same person unless it was asked for); scripts/security_sweep.py moves the
camera, and echolink/greet.py writes and sends the text. Standard library only.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHO = {"owner": "the owner", "loved_one": "the loved one", "Jamie": "Jamie"}
NOD = [(0, 1), (0, -1), (0, 1), (0, -1)]      # tilt up, down, up, down: two small nods (each is one 8% step; the camera is back where it was after)
GAP_S = 30 * 60


def _state(root: Path) -> dict:
    try:
        d = json.loads((root / "data" / "watch" / "hello_state.json").read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(root: Path, st: dict) -> None:
    p = root / "data" / "watch"
    p.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p, prefix=".h-")
    with os.fdopen(fd, "w") as f:
        json.dump(st, f)
    os.replace(tmp, p / "hello_state.json")


def claim(root: Path, who: str, key: str, now: float | None = None, force: bool = False) -> bool:
    """Is this a FRESH recognition worth a nod? Once per `key` (a follow request id or a visit). A repeat for the same person within 30 minutes is not fresh, unless `force` (they asked to be followed)."""
    now = now or time.time()
    if who not in WHO:
        return False
    st = _state(root)
    if key in st.get("keys", []):
        return False
    if not force and now - float((st.get("last") or {}).get(who, 0)) < GAP_S:
        return False
    st["keys"] = (st.get("keys", []) + [key])[-40:]
    st.setdefault("last", {})[who] = now
    _save(root, st)
    return True
