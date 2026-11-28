"""A tiny "I am alive" file for the long-running Echo services, read by scripts/watch_watchdog.py (the owner, 2026-11-18: services that freeze without exiting must be restarted).
beat("sweep") writes data/watch/hb-sweep.json at most every 10 seconds, so calling it inside loops is cheap. Standard library only."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_last: dict[str, float] = {}


def beat(name: str, root: Path = ROOT, every: float = 10.0) -> None:
    now = time.time()
    if now - _last.get(name, 0.0) < every:
        return
    _last[name] = now
    try:
        p = root / "data" / "watch"
        p.mkdir(parents=True, exist_ok=True)
        tmp = p / f".hb-{name}.tmp"
        tmp.write_text(json.dumps({"ts": now, "pid": os.getpid()}))
        os.replace(tmp, p / f"hb-{name}.json")
    except OSError:
        pass
