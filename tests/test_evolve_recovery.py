"""Recover Echo Evolve from a screen (tablet): the PIN is checked by Echo's core, never reaches plugin code, and keeps every PIN protection."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def ev(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, gate, paths, pin, protected, recovery
    paths.ensure(); pin.set_pin("4821"); protected.record("test baseline")
    gate.suspend("SECURITY: security code routes.py changed", by="supervisor")
    (paths.PROTECTED / "lockdown.json").write_text("{}")
    return type("E", (), dict(audit=audit, gate=gate, paths=paths, pin=pin, protected=protected, recovery=recovery, root=tmp_path))


def test_right_pin_recovers_wrong_pin_does_not(ev):
    started = []
    boot = lambda: started.append(1) or "timer back in service"          # noqa: E731
    r = ev.recovery.resume_from_screen("0000", bootstrap=boot)
    assert r["ok"] is False and "wrong PIN" in r["why"] and "4 tries left" in r["why"] and ev.gate.suspended() and started == []
    r = ev.recovery.resume_from_screen("4821", bootstrap=boot)
    assert r["ok"] and r["timer"] == "timer back in service" and started == [1]
    assert ev.gate.suspended() is None and not (ev.paths.PROTECTED / "lockdown.json").exists() and ev.gate.allowed()
    assert ev.recovery.resume_from_screen("4821", bootstrap=boot) == {"ok": True, "already": True, "note": "Echo Evolve is not suspended"}      # nothing to do twice


def test_the_pin_lockout_applies_from_the_tablet_too(ev):
    for i in range(5):
        r = ev.recovery.resume_from_screen("1111")
    assert r["ok"] is False and r["locked_for_s"] > 0
    r = ev.recovery.resume_from_screen("4821")                            # the RIGHT pin is refused while locked
    assert r["ok"] is False and "locked" in r["why"].lower() and ev.gate.suspended()
    assert ev.recovery.resume_from_screen("12")["ok"] is False
    log = __import__("re").sub(r'"(?:h|prev)": "[0-9a-f]{64}"', "", ev.paths.AUDIT.read_text())
    assert "recovery.refused_locked" in log and "4821" not in log and "1111" not in log


def test_garbage_input_is_refused_without_counting_as_a_try(ev):
    for bad in ("", "abcd", "12", "1" * 13, None, "12 34"):
        assert ev.recovery.resume_from_screen(bad)["ok"] is False
    assert ev.pin._load().get("fails", 0) == 0


def test_the_pin_never_reaches_plugin_code(ev, tmp_path, monkeypatch):
    from core import plugins as P
    plug = Path.home() / "newtricks" / "plugins" / "echo-evolve"
    if not plug.is_dir():
        pytest.skip("plugin not present")
    monkeypatch.setattr(P, "DIR", tmp_path / "plug")
    dest = P.DIR / "installed" / "echo-evolve"
    shutil.copytree(plug, dest, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(P, "_loaded", lambda: {"echo-evolve": {"enabled": True}})
    seen = []
    monkeypatch.setattr(P, "run_plugin", lambda *a, **k: seen.append(a) or json.dumps({"ok": False, "why": "plugin code ran"}))
    P.set_evolve_recover(lambda pin_code: ev.recovery.resume_from_screen(pin_code, bootstrap=lambda: "t"))
    try:
        out = json.loads(P.call_tool("echo-evolve", "recover", {"pin": "4821"}))
        assert out["ok"] is True and seen == []                           # handled by the core; run_plugin (the plugin's process) was never called
        assert ev.gate.suspended() is None
        # not from Echo's chat: the tool is hidden, and without the declared permission it is no special tool at all
        m = json.loads((dest / "plugin.json").read_text()); m["permissions"] = [p for p in m["permissions"] if p != "evolve:control"]
        (dest / "plugin.json").write_text(json.dumps(m))
        ev.gate.suspend("again", by="supervisor")
        P.call_tool("echo-evolve", "recover", {"pin": "4821"})
        assert seen and ev.gate.suspended()                                # went to the plugin (which does nothing), recovery did NOT happen
    finally:
        P.set_evolve_recover(None)
    real = json.loads((plug / "plugin.json").read_text())
    assert next(t for t in real["tools"] if t["name"] == "recover").get("hidden") is True
    import importlib.util
    spec = importlib.util.spec_from_file_location("pl", plug / "plugin.py"); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    assert json.loads(mod.run("recover", {"pin": "4821"}))["ok"] is False        # if it ever did reach the plugin, the plugin refuses
