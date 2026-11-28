"""Append-only, hash-chained audit log. Each line carries the hash of the previous one, so edits or deletions are detectable (verify())."""
from __future__ import annotations

import hashlib
import json
import threading
import time

from . import paths

_lock = threading.Lock()
GENESIS = "0" * 64


def _h(prev: str, body: dict) -> str:
    return hashlib.sha256((prev + json.dumps(body, sort_keys=True, separators=(",", ":"))).encode()).hexdigest()


def _last() -> str:
    try:
        with open(paths.AUDIT, "rb") as f:
            lines = f.read().splitlines()
        return json.loads(lines[-1])["h"] if lines else GENESIS
    except (OSError, ValueError, KeyError, IndexError):
        return GENESIS


def log(event: str, actor: str = "evolve", **detail) -> dict:
    """Never put secrets, PINs or message text in `detail`."""
    paths.ensure()
    with _lock:
        body = {"t": round(time.time(), 3), "event": event, "actor": actor, "detail": detail}
        rec = body | {"prev": _last()}
        rec["h"] = _h(rec["prev"], body)
        with open(paths.AUDIT, "a") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        return rec


def verify() -> dict:
    """{ok, entries, broken_at}: does every line chain to the one before it?"""
    prev, n = GENESIS, 0
    try:
        with open(paths.AUDIT) as f:
            for i, line in enumerate(f, 1):
                r = json.loads(line)
                body = {k: r[k] for k in ("t", "event", "actor", "detail")}
                if r.get("prev") != prev or r.get("h") != _h(prev, body):
                    return {"ok": False, "entries": n, "broken_at": i}
                prev, n = r["h"], n + 1
    except FileNotFoundError:
        return {"ok": True, "entries": 0, "broken_at": None}
    except (OSError, ValueError, KeyError):
        return {"ok": False, "entries": n, "broken_at": n + 1}
    return {"ok": True, "entries": n, "broken_at": None}


def tail(n: int = 20) -> list[dict]:
    try:
        with open(paths.AUDIT) as f:
            rows = [json.loads(x) for x in f.read().splitlines()[-n:]]
    except (OSError, ValueError):
        return []
    return [{"t": r["t"], "event": r["event"], "actor": r["actor"]} for r in rows]
