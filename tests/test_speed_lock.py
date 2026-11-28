"""Speed lock (the owner 2026-11-25: "keep everything we fixed as the default and no matter what the circumstance, don't let any process change this behavior. I want fast, fast, fast")."""
import json
import plistlib
import shutil
from pathlib import Path

import pytest

from core import speedlock as S

ROOT = Path(__file__).resolve().parents[1]


def _tree(tmp_path, **over):
    """A copy of the speed-relevant config in a temp folder, with changes applied."""
    (tmp_path / "config").mkdir()
    for f in ("speed_lock.json", "evolution.json", "echo.yaml"):
        shutil.copy(ROOT / "config" / f, tmp_path / "config" / f)
    shutil.copy(ROOT / "config" / "evolution.json", tmp_path / "config" / "evolution.json")
    plist = tmp_path / "ollama.plist"
    env = dict(json.loads((ROOT / "config" / "speed_lock.json").read_text())["ollama_env"])
    env.update(over.get("env", {}))
    plist.write_bytes(plistlib.dumps({"EnvironmentVariables": env}))
    if "evolution" in over:
        p = tmp_path / "config" / "evolution.json"
        d = json.loads(p.read_text()); d.update(over["evolution"]); p.write_text(json.dumps(d))
    if "scheduler" in over:
        (tmp_path / "config" / "scheduler.json").write_text(json.dumps(over["scheduler"]))
    if "yaml" in over:
        p = tmp_path / "config" / "echo.yaml"; p.write_text(over["yaml"](p.read_text()))
    return tmp_path, plist


def test_the_three_speed_behaviours_cannot_be_switched_off_by_a_file_or_a_variable(monkeypatch):
    from core.server import evolution_switch
    for name in ("stable_tools", "quiet_batch", "turn_warm"):
        monkeypatch.setenv("ECHO_" + name.upper(), "0")                      # an environment variable that says off
        assert S.locked(name) and evolution_switch(name) is True                 # still on
    assert not S.locked("notes_diet") and not S.locked("anything_else")          # only the speed behaviours are locked
    monkeypatch.setenv(S.EMERGENCY_ENV, "1")                                     # the one deliberate way out: a person editing the LaunchAgent
    assert not S.locked("stable_tools")


def test_the_live_system_matches_the_baseline_today():
    r = S.check(repair=False)
    assert r["ok"] and r["problems"] == [], r["problems"]


def test_a_flipped_config_switch_is_put_back_automatically(tmp_path):
    root, plist = _tree(tmp_path, evolution={"stable_tools": False, "quiet_batch": False})
    r = S.check(root, plist)                                                      # repair on (the default)
    assert sorted(r["repaired"]) == ["quiet_batch", "stable_tools"]
    d = json.loads((root / "config" / "evolution.json").read_text())
    assert d["stable_tools"] is True and d["quiet_batch"] is True
    assert S.check(root, plist)["repaired"] == []                                # and then it stays put


def test_drift_in_the_model_server_the_scheduler_or_keep_alive_is_reported_loudly(tmp_path):
    root, plist = _tree(tmp_path, env={"OLLAMA_KEEP_ALIVE": "5m", "OLLAMA_FLASH_ATTENTION": "0"}, scheduler={"background": False, "quiet_seconds": 90},
                        yaml=lambda t: t.replace('keep_alive: "4h"', 'keep_alive: "5m"'))
    r = S.check(root, plist)
    text = " | ".join(r["problems"])
    assert not r["ok"] and "OLLAMA_KEEP_ALIVE" in text and "OLLAMA_FLASH_ATTENTION" in text and "background work switched off" in text and "quiet_seconds is 90" in text and "keep_alive is 5m" in text


def test_a_missing_baseline_or_unreadable_settings_never_crash(tmp_path):
    assert S.check(tmp_path, tmp_path / "nope.plist")["ok"] is False
    root, _ = _tree(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path)
    assert isinstance(S.check(root, root / "missing.plist")["problems"], list)


def test_the_core_serves_the_speed_status_and_the_after_reply_read_has_no_off_switch(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from core.config import PersonaConfig
    from core.llm import EchoBackend
    from core.server import create_app
    from memory.store import MemoryStore
    monkeypatch.setenv("ECHO_TURN_WARM", "0")                                 # used to switch it off: no longer does anything
    c = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    j = c.get("/api/speed").json()
    assert j["turn_warm"] is True and j["locked_switches"] == ["quiet_batch", "stable_tools", "turn_warm"] and j["emergency_off"] is False
    src = (ROOT / "core" / "server.py").read_text()
    assert "turn_warm_on = True" in src and "ECHO_TURN_WARM" not in src and "speed.json" not in src          # no off switch left anywhere


def test_the_background_loop_and_the_startup_read_are_wired_to_stay_warm():
    src = (ROOT / "core" / "server.py").read_text()
    assert 'await keep_warm(reread, lambda: last_turn["at"], "startup", Preempted)' in src and 'keep_warm(reread, lambda: last_turn["at"], "plugin change", Preempted)' in src
    assert "speedlock.check" in src and "> 600" in src
