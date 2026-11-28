"""Approval PIN. Only a salted scrypt hash is stored (data/evolve/protected/pin.json, mode 600); the PIN never appears in code, config, logs or audit.
Wrong tries lock approvals (5 tries -> 15 min, doubling up to 24 h). Honest limit: a 4-digit PIN stored as a hash can be guessed offline by anyone who can
read that file, so the PIN is a SECOND factor beside the owner's own approval; the supervisor stage will move the hash out of this user's reach."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time

from . import audit, paths

TRIES = 5
BASE_LOCK_S = 900
MAX_LOCK_S = 86400
_N, _R, _P = 2 ** 14, 8, 1


def _hash(pin: str, salt: bytes) -> str:
    return hashlib.scrypt(pin.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32).hex()


def _load() -> dict:
    try:
        d = json.loads(paths.PIN_FILE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    paths.ensure()
    tmp = paths.PIN_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    os.replace(tmp, paths.PIN_FILE)


def is_set() -> bool:
    return bool(_load().get("hash"))


def locked_for(now: float | None = None) -> int:
    """Seconds until another try is allowed (0 = allowed)."""
    return max(0, int(_load().get("locked_until", 0) - (now or time.time())))


def verify(pin: str, now: float | None = None) -> bool:
    now = now or time.time()
    d = _load()
    if not d.get("hash") or not isinstance(pin, str) or not re.fullmatch(r"\d{4,12}", pin):
        return False
    if d.get("locked_until", 0) > now:
        audit.log("pin.refused_locked", actor="approver")
        return False
    ok = hmac.compare_digest(_hash(pin, bytes.fromhex(d["salt"])), d["hash"])
    if ok:
        d.update(fails=0, locked_until=0, lockouts=d.get("lockouts", 0))
        _save(d)
        return True
    d["fails"] = d.get("fails", 0) + 1
    if d["fails"] >= TRIES:
        d["lockouts"] = d.get("lockouts", 0) + 1
        d["locked_until"] = now + min(MAX_LOCK_S, BASE_LOCK_S * 2 ** (d["lockouts"] - 1))
        d["fails"] = 0
        audit.log("pin.locked", actor="approver", seconds=int(d["locked_until"] - now))
    _save(d)
    audit.log("pin.wrong", actor="approver")
    return False


def set_pin(new: str, old: str | None = None) -> bool:
    """First time: no `old`. Changing: `old` must verify. Returns success."""
    if not re.fullmatch(r"\d{4,12}", new or ""):
        return False
    if is_set() and not (old and verify(old)):
        return False
    salt = os.urandom(16)
    d = _load()
    d.update(salt=salt.hex(), hash=_hash(new, salt), fails=0, locked_until=0, changed=round(time.time()))
    _save(d)
    audit.log("pin.changed" if old else "pin.created", actor="owner")
    try:
        from . import protected
        if protected.load() is not None:
            protected.record("pin " + ("changed" if old else "created"), actor="owner")
    except Exception:  # noqa: BLE001
        pass
    return True


def status() -> dict:
    d = _load()
    return {"set": bool(d.get("hash")), "locked_for_s": locked_for(), "changed": d.get("changed")}
