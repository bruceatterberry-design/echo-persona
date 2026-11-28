"""One question every Echo Evolve worker must ask before acting: may I run? Fails CLOSED (any doubt = no)."""
from __future__ import annotations

import json
import time

from . import audit, config, paths, pin


def suspended() -> dict | None:
    try:
        d = json.loads(paths.LOCK.read_text())
        return d if isinstance(d, dict) else {"reason": "unreadable lock file"}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"reason": "unreadable lock file"}      # fail closed


def supervisor_ok() -> bool:
    """Once the installer marked the supervisor as required, Echo Evolve runs ONLY while its heartbeat is fresh (fail closed)."""
    if not (paths.PROTECTED / "supervisor_required").exists():
        return True
    try:
        return time.time() - json.loads((paths.PROTECTED / "heartbeat.json").read_text())["t"] < 90
    except (OSError, ValueError, KeyError):
        return False


def allowed() -> bool:
    try:
        return bool(config.load()["enabled"]) and suspended() is None and supervisor_ok()
    except Exception:  # noqa: BLE001
        return False


def suspend(reason: str, by: str = "supervisor") -> None:
    """Kill switch. Anyone may suspend (that is the safe direction). Resuming needs the PIN."""
    paths.ensure()
    paths.LOCK.write_text(json.dumps({"reason": str(reason)[:300], "by": by, "at": round(time.time())}))
    audit.log("suspended", actor=by, reason=str(reason)[:300])


def resume(pin_code: str) -> bool:
    if suspended() is None:
        return True
    if not pin.verify(pin_code):
        return False
    paths.LOCK.unlink(missing_ok=True)
    audit.log("resumed", actor="owner")
    try:      # authorised recovery after a security trip: lift the lockdown and accept the state the owner has inspected as the new baseline
        (paths.PROTECTED / "lockdown.json").unlink(missing_ok=True)
        from . import protected
        if protected.load() is not None:
            protected.record("recovery approved by the owner", actor="owner")
    except Exception:  # noqa: BLE001
        pass
    return True
