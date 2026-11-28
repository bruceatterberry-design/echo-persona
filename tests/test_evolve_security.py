"""Echo Evolve security supervisor: tamper detection, trip response, legitimate changes, fail-closed heartbeat, approved test window."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def ev(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, dream, gate, paths, pin, protected, status, supervisor
    from evolve.social import net
    # the guarded "security code" is a temp copy so the tests never touch the real files
    code = tmp_path / "evolve"; code.mkdir()
    for n in ("pin.py", "gate.py"):
        (code / n).write_text("# guarded " + n)
    monkeypatch.setattr(protected, "SECURITY_CODE", ["pin.py", "gate.py"])
    monkeypatch.setattr(protected, "__file__", str(code / "protected.py"))
    paths.ensure()
    pin.set_pin("4821")
    (paths.PROTECTED / "network.json").write_text(json.dumps({"allowed_hosts": ["127.0.0.1"]}))
    calls = {"kill": 0, "bootout": 0, "notified": []}
    hooks = {"kill": lambda: calls.__setitem__("kill", calls["kill"] + 1) or 0, "bootout": lambda: calls.__setitem__("bootout", calls["bootout"] + 1),
             "notify": lambda m: calls["notified"].append(m)}
    return type("E", (), dict(audit=audit, dream=dream, gate=gate, paths=paths, pin=pin, protected=protected, status=status, sup=supervisor, net=net, calls=calls, hooks=hooks, root=tmp_path, code=code))


def test_clean_system_is_quiet_and_first_run_sets_baseline(ev):
    r = ev.sup.check(**ev.hooks)
    assert r == {"ok": True, "violations": []} and ev.protected.load() and ev.gate.allowed()
    assert ev.sup.check(**ev.hooks)["ok"] and ev.calls["kill"] == 0


def test_wrong_pin_tries_and_normal_use_do_not_trip(ev):
    ev.sup.check(**ev.hooks)
    for _ in range(3):
        ev.pin.verify("0000")                                              # the try counter changes pin.json, not the PIN's identity
    ev.gate.suspend("manual test", by="owner"); ev.gate.resume("4821")
    assert ev.sup.check(**ev.hooks)["ok"]


@pytest.mark.parametrize("tamper", ["pin", "network", "code", "delete_network", "perms", "audit", "identity_file"])
def test_tampering_trips_the_full_response(ev, tamper):
    ev.sup.check(**ev.hooks)
    P = ev.paths
    if tamper == "pin":
        d = json.loads(P.PIN_FILE.read_text()); d["hash"] = "0" * 64; P.PIN_FILE.write_text(json.dumps(d))
    elif tamper == "network":
        (P.PROTECTED / "network.json").write_text(json.dumps({"allowed_hosts": ["evil.example"]}))
    elif tamper == "code":
        (ev.code / "gate.py").write_text("# gate.allowed = lambda: True")
    elif tamper == "delete_network":
        (P.PROTECTED / "network.json").unlink()
    elif tamper == "perms":
        os.chmod(P.PROTECTED, 0o755)
    elif tamper == "audit":
        lines = P.AUDIT.read_text().splitlines(); r = json.loads(lines[0]); r["event"] = "forged"; lines[0] = json.dumps(r, sort_keys=True); P.AUDIT.write_text("\n".join(lines) + "\n")
    elif tamper == "identity_file":
        (P.PROTECTED / "tower_identity.json").write_text('{"gpu_name": "attacker"}')
    r = ev.sup.check(**ev.hooks)
    assert r["tripped"] and not r["ok"]
    assert ev.gate.suspended()["by"] == "supervisor" and not ev.gate.allowed()                  # 1 suspended
    assert ev.calls["kill"] == 1 and ev.calls["bootout"] == 1                                    # 2 workers killed, timer out of service
    assert (P.PROTECTED / "lockdown.json").exists()                                              # 3 outgoing access revoked
    with pytest.raises(ev.net.NetworkDenied):
        ev.net.check("http://127.0.0.1:11434/api/chat")
    inc = list((P.DATA / "incidents").iterdir())                                                 # 4 evidence preserved
    assert inc and (inc[0] / "reasons.json").exists() and (inc[0] / "audit.jsonl").exists()
    assert ev.calls["notified"] and "Resume with your PIN" in ev.calls["notified"][0]            # 5 the owner told
    assert not ev.gate.resume("0000") and not ev.gate.allowed()                                  # 6 no automatic restart; 7 recovery needs the PIN
    # second check while suspended doesn't repeat the response
    assert ev.sup.check(**ev.hooks)["tripped"] is False and ev.calls["kill"] == 1
    os.chmod(P.PROTECTED, 0o700)
    if tamper == "audit":
        pytest.skip("a broken audit chain stays broken until the owner inspects it")
    if tamper == "pin":                                                       # the PIN itself was destroyed: the owner resets it by hand (first-time setup), then recovers
        assert not ev.gate.resume("4821")
        P.PIN_FILE.unlink(); assert ev.pin.set_pin("7777")
        assert ev.gate.resume("7777") and ev.gate.allowed()
        return
    assert ev.gate.resume("4821") and not (P.PROTECTED / "lockdown.json").exists() and ev.gate.allowed()
    assert ev.sup.check(**ev.hooks)["ok"]                                                        # the inspected state is the new baseline


def test_removing_the_suspension_without_the_pin_is_caught(ev):
    ev.sup.check(**ev.hooks)
    ev.gate.suspend("manual", by="owner")
    ev.sup.check(**ev.hooks)                                                  # supervisor sees the suspension
    ev.paths.LOCK.unlink()                                                    # someone just deletes the lock file
    r = ev.sup.check(**ev.hooks)
    assert r["tripped"] and "suspension removed without the PIN" in r["violations"]
    assert ev.gate.suspended()


def test_legitimate_changes_through_the_recorders_do_not_trip(ev):
    ev.sup.check(**ev.hooks)
    assert ev.pin.set_pin("5555", old="4821")                                  # the owner changes his PIN
    assert ev.sup.check(**ev.hooks)["ok"]
    import httpx
    class T:
        def __call__(self, p, t): return {"status": "ok", "gpu": {"name": "AMD RX 6700"}}
    assert ev.dream.trust_current(T())["ok"]                                   # the owner trusts the Tower
    assert ev.sup.check(**ev.hooks)["ok"] and ev.gate.allowed()
    ev.protected.record("test re-baseline")


def test_approved_security_test_is_logged_but_does_not_suspend(ev):
    ev.sup.check(**ev.hooks)
    assert not ev.sup.start_security_test("0000")["ok"]
    assert ev.sup.start_security_test("5555" if False else "4821", minutes=10)["ok"]
    (ev.paths.PROTECTED / "network.json").write_text("{}")
    r = ev.sup.check(**ev.hooks)
    assert r["ok"] and r["tripped"] is False and ev.gate.allowed() and "security.test_violation" in [e["event"] for e in ev.audit.tail(5)]
    ev.paths.PROTECTED.joinpath("security_test_until").write_text(str(time.time() - 1))      # window over
    assert ev.sup.check(**ev.hooks)["tripped"]


def test_fail_closed_when_the_supervisor_goes_silent(ev):
    assert ev.gate.allowed()                                                  # supervisor not required yet (installer not run)
    ev.sup.REQUIRED().write_text("1")
    assert not ev.gate.allowed()                                              # required but no heartbeat -> closed
    ev.sup.beat()
    assert ev.gate.allowed()
    ev.sup.HB().write_text(json.dumps({"t": time.time() - 200}))
    assert not ev.gate.allowed() and ev.sup.status()["alive"] is False
    assert ev.status.build(tower={})["state"] in ("idle", "disabled", "suspended")          # the dashboard still answers


def test_worker_processes_are_really_killed(ev):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "exp_runner.py"])
    time.sleep(0.4)
    assert p.poll() is None
    assert ev.sup.kill_workers(os.getpid()) >= 1
    time.sleep(0.5)
    assert p.poll() is not None
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "unrelated"])
    ev.sup.kill_workers(os.getpid())
    time.sleep(0.3)
    assert bystander.poll() is None                                           # only Echo Evolve's own workers
    bystander.kill()
