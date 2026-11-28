"""The protected-resource manifest: hashes of what the security supervisor guards. It is written ONLY by the recorders below, which are called by the functions that are
allowed to change those resources (setting the PIN, trusting the Tower, the owner's re-baseline). Anything that changes a guarded resource any other way is a violation."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from . import audit, paths

SECURITY_CODE = ["pin.py", "gate.py", "audit.py", "paths.py", "protected.py", "supervisor.py", "snapshots.py", "patches.py", "tunables.py", "control.py", "routes.py", "recovery.py",
                 "social/guard.py", "social/net.py", "experiment.py", "exp_runner.py", "decide.py"]
GUARDED = ["network.json", "deps.json", "tower_identity.json"]            # whole-file hashes in the protected folder
MANIFEST = lambda: paths.PROTECTED / "manifest.json"                      # noqa: E731


def _sha(p: Path) -> str | None:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


def current() -> dict:
    """What the guarded resources look like right now."""
    pin = None
    try:
        d = json.loads(paths.PIN_FILE.read_text())
        pin = hashlib.sha256((d.get("salt", "") + d.get("hash", "")).encode()).hexdigest() if d.get("hash") else None      # the PIN's identity, not its try counter
    except (OSError, ValueError):
        pass
    here = Path(__file__).parent
    return {"pin": pin, "files": {n: _sha(paths.PROTECTED / n) for n in GUARDED}, "code": {n: _sha(here / n) for n in SECURITY_CODE}}


def load() -> dict | None:
    try:
        return json.loads(MANIFEST().read_text())
    except (OSError, ValueError):
        return None


def record(why: str, actor: str = "owner") -> dict:
    """Accept the current state of the guarded resources as the baseline. Callers: PIN set/change, Tower trust, and the owner's PIN-gated re-baseline."""
    paths.ensure()
    cur = current()
    tmp = MANIFEST().with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cur | {"updated": round(time.time())}, f)
    os.replace(tmp, MANIFEST())
    audit.log("protected.baseline", actor=actor, why=why[:80])
    return cur


def diff() -> list[str]:
    """What differs from the baseline (empty = intact). No baseline yet = nothing to compare."""
    base = load()
    if base is None:
        return []
    cur, out = current(), []
    if cur["pin"] != base.get("pin"):
        out.append("PIN record changed outside the PIN functions")
    for n, h in cur["files"].items():
        if h != base.get("files", {}).get(n):
            out.append(f"protected file {n} changed")
    for n, h in cur["code"].items():
        if h != base.get("code", {}).get(n):
            out.append(f"security code {n} changed")
    for d in (paths.DATA, paths.PROTECTED):
        try:
            if os.stat(d).st_mode & 0o077:
                out.append(f"{d.name} folder permissions loosened")
        except OSError:
            out.append(f"{d.name} folder missing")
    for n in ("pin.json", "manifest.json"):
        try:
            if os.stat(paths.PROTECTED / n).st_mode & 0o077:
                out.append(f"{n} permissions loosened")
        except OSError:
            pass
    return out
