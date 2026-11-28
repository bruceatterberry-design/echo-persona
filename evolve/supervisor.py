"""Security supervisor (brief section 6). A SEPARATE process (`python -m evolve supervisor`, LaunchAgent com.echopersona.evolve-supervisor, KeepAlive) that Echo Evolve's
learning, optimisation and worker code cannot reach: it is not imported by them, and the code it guards (evolve/protected.py SECURITY_CODE) is hashed.
Every 10 s it (1) writes a heartbeat, (2) checks that the guarded resources still match the baseline recorded by the functions allowed to change them, the audit chain is
intact, the permissions are tight, and a suspension was not removed without the PIN. On a violation it TRIPS: suspends Echo Evolve (needs the PIN to resume), kills its
worker processes, takes the timer LaunchAgent out of service, locks down every outgoing provider call (protected/lockdown.json), preserves the logs in data/evolve/incidents/,
and notifies the owner on the Mac. Echo's conversation, avatar, voice and memory do not depend on any of this and keep running.
FAIL CLOSED: if the supervisor dies, the heartbeat goes stale and gate.allowed() says no (once the installer has marked the supervisor as required).
HONEST LIMITS: same-user processes can read these files and this process can't see READS (that needs a root-level monitor); it detects MODIFICATION, deletion, loosened
permissions, broken logs and bypassed suspension. Legitimate administration is recognised because it goes through the recorder functions (which log who did it); approved
security testing is a PIN-started window (`python -m evolve security-test`) in which violations are logged but do not suspend."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time

from . import audit, gate, paths, pin, protected

INTERVAL = 10
STALE_S = 90
LABEL_TIMER = "com.echopersona.evolve-sync"
WORKERS = ("evolve timer-tick", "evolve dream-sync", "exp_runner.py", "evolve.social")
HB = lambda: paths.PROTECTED / "heartbeat.json"                       # noqa: E731
STATE = lambda: paths.PROTECTED / "supervisor_state.json"             # noqa: E731
REQUIRED = lambda: paths.PROTECTED / "supervisor_required"            # noqa: E731
LOCKDOWN = lambda: paths.PROTECTED / "lockdown.json"                  # noqa: E731
TESTING = lambda: paths.PROTECTED / "security_test_until"             # noqa: E731


def beat() -> None:
    paths.ensure()
    HB().write_text(json.dumps({"t": time.time(), "pid": os.getpid()}))


def heartbeat_age(now: float | None = None) -> float | None:
    try:
        return (now or time.time()) - json.loads(HB().read_text())["t"]
    except (OSError, ValueError, KeyError):
        return None


def is_required() -> bool:
    return REQUIRED().exists()


def testing_window(now: float | None = None) -> bool:
    try:
        return float(TESTING().read_text()) > (now or time.time())
    except (OSError, ValueError):
        return False


def start_security_test(pin_code: str, minutes: int = 15) -> dict:
    """the owner starts an approved security test: violations are logged as test events for `minutes` (max 60) instead of suspending."""
    if not pin.verify(pin_code):
        return {"ok": False, "why": "pin refused"}
    until = time.time() + 60 * max(1, min(60, minutes))
    TESTING().write_text(str(until))
    audit.log("security.test_window", actor="owner", minutes=minutes)
    return {"ok": True, "until": round(until)}


def violations() -> list[str]:
    v = list(protected.diff())
    a = audit.verify()
    if not a["ok"]:
        v.append(f"audit log chain broken at entry {a['broken_at']}")
    try:
        st = json.loads(STATE().read_text())
    except (OSError, ValueError):
        st = {}
    if st.get("suspended_seen") and gate.suspended() is None:
        recent = audit.tail(200)
        if not any(e["event"] == "resumed" and e["t"] >= st["suspended_seen"] for e in recent):
            v.append("suspension removed without the PIN")
    return v


def kill_workers(own_pid: int | None = None) -> int:
    own = own_pid or os.getpid()
    n = 0
    for pat in WORKERS:
        try:
            out = subprocess.run(["/usr/bin/pgrep", "-f", pat], capture_output=True, text=True, timeout=5).stdout.split()
        except Exception:  # noqa: BLE001
            continue
        for pid in (int(x) for x in out if x.isdigit()):
            if pid != own and pid != os.getppid():
                try:
                    os.kill(pid, signal.SIGKILL)
                    n += 1
                except OSError:
                    pass
    return n


def _bootout_timer() -> None:
    subprocess.run(["/bin/launchctl", "bootout", f"gui/{os.getuid()}/{LABEL_TIMER}"], capture_output=True, timeout=10)


def _notify(msg: str) -> None:
    try:
        subprocess.run(["/usr/bin/osascript", "-e", f'display notification {json.dumps(msg)} with title "Echo Evolve suspended" sound name "Basso"'], capture_output=True, timeout=10)
    except Exception:  # noqa: BLE001
        pass


def trip(reasons: list[str], kill=kill_workers, bootout=_bootout_timer, notify=_notify) -> dict:
    """Suspend, kill workers, revoke outgoing access, keep the evidence, tell the owner. Each step is attempted even if an earlier one fails."""
    done: dict = {}
    reason = "; ".join(reasons)[:280]
    for name, fn in (("suspend", lambda: gate.suspend("SECURITY: " + reason, by="supervisor")), ("workers_killed", kill), ("timer_stopped", bootout),
                     ("lockdown", lambda: LOCKDOWN().write_text(json.dumps({"at": round(time.time()), "reason": reason}))),
                     ("evidence", lambda: _preserve(reasons)), ("notified", lambda: notify("Security check failed: " + reason[:120] + ". Echo keeps working. Resume with your PIN."))):
        try:
            r = fn()
            done[name] = r if isinstance(r, (int, str)) else True
        except Exception as e:  # noqa: BLE001
            done[name] = f"failed: {type(e).__name__}"
    audit.log("security.trip", actor="supervisor", reasons=reasons[:5], steps=sorted(done))
    return done


def _preserve(reasons) -> str:
    d = paths.DATA / "incidents" / time.strftime("%Y%m%d-%H%M%S")
    d.mkdir(parents=True, exist_ok=True)
    for f in (paths.AUDIT, protected.MANIFEST(), STATE(), HB()):
        if f.exists():
            shutil.copy2(f, d / f.name)
    (d / "reasons.json").write_text(json.dumps({"at": round(time.time()), "reasons": reasons, "current": protected.current()}, indent=1))
    d.chmod(0o700)
    return d.name


def check(now: float | None = None, **hooks) -> dict:
    """One supervision pass. Returns {ok, violations, tripped?}."""
    now = now or time.time()
    beat()
    if protected.load() is None:
        protected.record("first baseline (supervisor started)", actor="supervisor")
    v = violations()
    try:
        st = json.loads(STATE().read_text())
    except (OSError, ValueError):
        st = {}
    lock = gate.suspended()
    if lock and not st.get("suspended_seen"):
        st["suspended_seen"] = now
    if not lock:
        st["suspended_seen"] = None
    STATE().write_text(json.dumps(st))
    if not v:
        return {"ok": True, "violations": []}
    if testing_window(now):
        audit.log("security.test_violation", actor="supervisor", reasons=v[:5])
        return {"ok": True, "violations": v, "tripped": False, "note": "approved security test window: logged, not suspended"}
    if lock and lock.get("by") == "supervisor":
        return {"ok": False, "violations": v, "tripped": False, "note": "already suspended by the supervisor"}
    return {"ok": False, "violations": v, "tripped": True, "steps": trip(v, **hooks)}


def run_forever() -> None:
    audit.log("supervisor.started", actor="supervisor", pid=os.getpid())
    while True:
        try:
            check()
        except Exception as e:  # noqa: BLE001
            audit.log("supervisor.error", actor="supervisor", err=type(e).__name__)
        time.sleep(INTERVAL)


def status() -> dict:
    age = heartbeat_age()
    return {"required": is_required(), "heartbeat_age_s": round(age) if age is not None else None, "alive": age is not None and age < STALE_S, "testing_window": testing_window(),
            "lockdown": LOCKDOWN().exists(), "baseline": bool(protected.load())}
