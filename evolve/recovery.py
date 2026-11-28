"""Recovery from a screen (the owner, 2026-11-13: "use my tablet to enter the 4 digit PIN to take Echo Evolve out of lockdown").
Reached only from the Echo Evolve plugin's OWN screens (core/plugins.py call_tool), BEFORE any plugin code runs, so the PIN never goes into the plugin's process. It does exactly one
thing: gate.resume(PIN) (which also lifts the lockdown and accepts the current files as the new baseline, as `python -m evolve resume` does), then puts the dream-sync timer back.
The PIN's own protections apply: 5 wrong tries lock it for 15 minutes (doubling), every attempt is audit-logged with where it came from, and a locked PIN says how long. the owner should
look at the incident (Security view / data/evolve/incidents/) before recovering: recovering accepts the files as they are now."""
from __future__ import annotations

import os
import subprocess

from . import audit, gate, paths, pin

LABEL = "com.echopersona.evolve-sync"


def _bootstrap_timer() -> str:
    plist = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
    if not os.path.exists(plist):
        return "timer not installed (run scripts/install_evolve_sync.sh on the Mac)"
    try:
        r = subprocess.run(["/bin/launchctl", "bootstrap", f"gui/{os.getuid()}", plist], capture_output=True, text=True, timeout=10)
        return "timer back in service" if r.returncode == 0 else ("timer already running" if "already" in (r.stderr + r.stdout).lower() or r.returncode in (5, 37) else "timer could not be restarted")
    except Exception:  # noqa: BLE001
        return "timer could not be restarted"


def resume_from_screen(pin_code: str, source: str = "plugin screen", bootstrap=_bootstrap_timer) -> dict:
    lock = gate.suspended()
    wait = pin.locked_for()
    if wait:
        audit.log("recovery.refused_locked", actor=source, seconds=wait)
        return {"ok": False, "why": f"PIN locked for {wait // 60 + 1} more minutes after too many wrong tries", "locked_for_s": wait}
    if lock is None and not (paths.PROTECTED / "lockdown.json").exists():
        return {"ok": True, "already": True, "note": "Echo Evolve is not suspended"}
    if not (isinstance(pin_code, str) and pin_code.isdigit() and 4 <= len(pin_code) <= 12):
        return {"ok": False, "why": "enter your 4-digit PIN"}
    ok = gate.resume(pin_code)
    audit.log("recovery.attempt", actor=source, ok=ok)
    if not ok:
        left = max(0, pin.TRIES - (pin._load().get("fails", 0)))
        return {"ok": False, "why": "wrong PIN" + (f" ({left} tries left before a 15-minute lock)" if left else ""), "locked_for_s": pin.locked_for()}
    return {"ok": True, "timer": bootstrap(), "note": "Echo Evolve is running again. The files as they are now are the new baseline."}
