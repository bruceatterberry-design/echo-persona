"""Echo Evolve Stage 1: functional tests of the foundation (audit chain, PIN lockout, fail-closed gate, store, honest status)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def ev(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    import evolve
    from evolve import audit, config, gate, modules, paths, pin, status, store
    return type("E", (), dict(audit=audit, config=config, gate=gate, modules=modules, paths=paths, pin=pin, status=status, store=store))


def test_audit_chain_detects_tampering(ev):
    for i in range(3):
        ev.audit.log("x", n=i)
    assert ev.audit.verify() == {"ok": True, "entries": 3, "broken_at": None}
    lines = ev.paths.AUDIT.read_text().splitlines()
    rec = json.loads(lines[1]); rec["detail"]["n"] = 99
    lines[1] = json.dumps(rec, sort_keys=True)
    ev.paths.AUDIT.write_text("\n".join(lines) + "\n")
    v = ev.audit.verify()
    assert not v["ok"] and v["broken_at"] == 2


def test_pin_never_stored_plain_and_locks_out(ev):
    assert not ev.pin.is_set() and not ev.pin.verify("1234")
    assert ev.pin.set_pin("4821")
    raw = ev.paths.PIN_FILE.read_text() + __import__("re").sub(r'"(?:h|prev)": "[0-9a-f]{64}"', "", ev.paths.AUDIT.read_text())
    assert "4821" not in raw
    assert oct(ev.paths.PIN_FILE.stat().st_mode & 0o777) == "0o600"
    assert ev.pin.verify("4821")
    for _ in range(ev.pin.TRIES):
        assert not ev.pin.verify("0000")
    assert ev.pin.locked_for() > 0
    assert not ev.pin.verify("4821")            # locked, even the right PIN is refused
    assert "4821" not in __import__("re").sub(r'"(?:h|prev)": "[0-9a-f]{64}"', "", ev.paths.AUDIT.read_text())


def test_pin_change_needs_old_pin(ev):
    assert ev.pin.set_pin("4821")
    assert not ev.pin.set_pin("5555")
    assert not ev.pin.set_pin("5555", old="1111")
    assert ev.pin.set_pin("5555", old="4821") and ev.pin.verify("5555") and not ev.pin.verify("4821")
    assert not ev.pin.set_pin("12", old="5555")  # must be digits, 4+


def test_gate_fails_closed_and_resume_needs_pin(ev):
    assert ev.gate.allowed()
    ev.gate.suspend("test")
    assert not ev.gate.allowed()
    ev.pin.set_pin("4821")
    assert not ev.gate.resume("0000") and not ev.gate.allowed()
    assert ev.gate.resume("4821") and ev.gate.allowed()
    ev.paths.LOCK.write_text("{not json")
    assert not ev.gate.allowed()                 # corrupt lock = still closed
    ev.paths.LOCK.unlink()
    ev.config.set_enabled(False)
    assert not ev.gate.allowed()


def test_config_ignores_bad_values(ev):
    ev.paths.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    ev.paths.CONFIG.write_text(json.dumps({"enabled": "yes", "research": {"max_per_day": "lots"}, "bogus": 1}))
    c = ev.config.load()
    assert c["enabled"] is True and c["research"]["max_per_day"] == 5 and "bogus" not in c
    ev.paths.CONFIG.write_text("garbage")
    assert ev.config.load()["enabled"] is True


def test_store_roundtrip_and_counts(ev):
    ev.store.add_history("note", "hello")
    assert ev.store.history()[0]["summary"] == "hello"
    assert ev.store.counts()["history"] == 1 and ev.store.proposals() == []


def test_status_is_honest(ev):
    s = ev.status.build(tower={"online": False, "reason": "off", "capabilities": 0})
    assert s["state"] == "idle" and s["tower"]["online"] is False
    assert not any(m["status"] == "operational" for m in s["modules"])      # nothing may claim to be operational at Stage 1
    assert "not enforcing" in s["security"]["supervisor"].lower()
    ev.gate.suspend("t")
    assert ev.status.build(tower={})["state"] == "suspended"
    json.dumps(s)


def test_core_routes_status_enable_suspend_resume(tmp_path, monkeypatch):
    """The /api/evolve routes (evolve/routes.py, mounted by core/server.py), with every Echo Evolve path redirected to a temp folder (never live data)."""
    from fastapi.testclient import TestClient
    from evolve import paths, pin
    for name, rel in (("CONFIG", "config.json"), ("DATA", "d"), ("PROTECTED", "d/protected"), ("DB", "d/e.sqlite"), ("AUDIT", "d/audit.jsonl"),
                      ("LOCK", "d/protected/SUSPENDED.json"), ("PIN_FILE", "d/protected/pin.json")):
        monkeypatch.setattr(paths, name, tmp_path / rel)
    from fastapi import FastAPI
    from evolve import routes
    app = FastAPI()
    routes.register(app)
    c, H = TestClient(app), {"x-echo-admin": "1"}
    s = c.get("/api/evolve/status").json()
    assert s["name"] == "Echo Evolve" and s["state"] == "idle"
    assert c.post("/api/evolve/enabled", json={"on": False}).status_code == 403          # needs the admin header
    assert c.post("/api/evolve/enabled", headers=H, json={"on": False}).json() == {"enabled": False}
    assert c.get("/api/evolve/status").json()["state"] == "disabled"
    c.post("/api/evolve/enabled", headers=H, json={"on": True})
    pin.set_pin("4821")
    assert c.post("/api/evolve/suspend", headers=H, json={"reason": "t"}).json() == {"suspended": True}
    assert c.get("/api/evolve/status").json()["state"] == "suspended"
    assert c.post("/api/evolve/enabled", headers=H, json={"on": True}).status_code == 409      # can't just switch back on
    assert c.post("/api/evolve/resume", headers=H, json={"pin": "0000"}).status_code == 403
    assert c.post("/api/evolve/resume", headers=H, json={"pin": "4821"}).json() == {"resumed": True}
    assert c.get("/api/evolve/status").json()["state"] == "idle"


PLUGIN = Path.home() / "newtricks" / "plugins" / "echo-evolve"


@pytest.mark.skipif(not PLUGIN.is_dir(), reason="~/newtricks/plugins/echo-evolve not present")
def test_plugin_gets_status_only_when_declared_and_reads_it(tmp_path, monkeypatch):
    """core/plugins.py hands the plugin a read-only status snapshot (EVOLVE_READERS + 'evolve:read'); the real plugin turns it into honest text."""
    import shutil
    import core.plugin_runner as pr
    from core import plugins as P
    monkeypatch.setattr(P, "DIR", tmp_path)
    dest = tmp_path / "installed" / "echo-evolve"
    shutil.copytree(PLUGIN, dest, ignore=shutil.ignore_patterns("__pycache__"))
    m = json.loads((dest / "plugin.json").read_text())
    assert P.valid_manifest(m, "echo-evolve") and "evolve:read" in m["permissions"]
    runner = [sys.executable, "-I", pr.__file__, str(dest)]
    snap = {"version": "9.9", "state": "idle", "summary": "0 of 11 modules operational.", "modules": [], "tower": {"online": False, "reason": "off"},
            "security": {"supervisor": "stub (not enforcing)"}}
    P.set_evolve_provider(lambda: snap)
    try:
        out = P.run_plugin("echo-evolve", "status", {}, runner=runner)
        assert "0 of 11 modules operational" in out and "offline (off)" in out and "not enforcing" in out
        P.set_evolve_provider(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        assert "isn't available" in P.run_plugin("echo-evolve", "status", {}, runner=runner)        # engine trouble = honest message, no crash
        P.set_evolve_provider(None)
        assert "isn't available" in P.run_plugin("echo-evolve", "status", {}, runner=runner)
    finally:
        P.set_evolve_provider(None)
    assert not P.ondemand_ok({"id": "echo-evolve", "status": "ready"}) if hasattr(P, "ondemand_ok") else True
