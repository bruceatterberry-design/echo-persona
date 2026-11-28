"""The Home plugin's camera buttons: reachable ONLY from the plugin's own screens (call_tool), only with the manifest's watch:control permission,
and Echo's own tool calls (chat) never reach the camera. The real Home manifest is used, so a manifest change that breaks this is caught."""
import json
from pathlib import Path

import pytest

from core import plugins as P

HOME_MANIFEST = Path.home() / "newtricks" / "plugins" / "home" / "plugin.json"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    if not HOME_MANIFEST.exists():
        pytest.skip("the newtricks repo isn't on this machine")
    monkeypatch.setattr(P, "DIR", tmp_path)
    d = tmp_path / "installed" / "home"
    d.mkdir(parents=True)
    (d / "plugin.json").write_text(HOME_MANIFEST.read_text())
    (d / "plugin.py").write_text("def run(tool, args):\n    return 'plugin code ran'\n")
    (tmp_path / "loaded.json").write_text(json.dumps({"home": {"enabled": True}}))
    asked = []
    monkeypatch.setattr(P, "_watch_controller", lambda a: asked.append(a) or {"ok": True, "say": "done"})
    monkeypatch.setattr(P, "run_plugin", lambda *a, **k: "plugin code ran")
    return asked


def test_real_manifest_is_valid_and_declares_the_permission():
    m = P.valid_manifest(json.loads(HOME_MANIFEST.read_text()), "home")
    assert m is not None and len(m["tools"]) <= 5
    assert {"watch:read", "watch:control", "store:read", "store:write"} <= set(m["permissions"])


def test_a_screen_button_reaches_the_core_and_never_the_plugin_code(installed):
    out = json.loads(P.call_tool("home", "home", {"view": "camera_ctl", "do": "goto", "name": "street", "minutes": 15}))
    assert out == {"ok": True, "say": "done"} and installed == [{"view": "camera_ctl", "do": "goto", "name": "street", "minutes": 15}]


def test_ordinary_views_still_run_the_plugin(installed):
    assert P.call_tool("home", "home", {"view": "camera"}) == "plugin code ran" and installed == []
    assert P.call_tool("home", "home", {"view": "overview"}) == "plugin code ran" and installed == []


def test_without_the_manifest_permission_the_hook_does_nothing(installed, tmp_path):
    p = tmp_path / "installed" / "home" / "plugin.json"
    m = json.loads(p.read_text())
    m["permissions"] = [x for x in m["permissions"] if x != "watch:control"]
    p.write_text(json.dumps(m))
    assert P.call_tool("home", "home", {"view": "camera_ctl", "do": "goto", "name": "street"}) == "plugin code ran" and installed == []


def test_other_plugins_cannot_use_it(installed, tmp_path):
    d = tmp_path / "installed" / "social"
    d.mkdir(parents=True)
    m = json.loads(HOME_MANIFEST.read_text())
    m["id"] = "social"
    (d / "plugin.json").write_text(json.dumps(m))
    (d / "plugin.py").write_text("def run(t, a):\n    return 'x'\n")
    (tmp_path / "loaded.json").write_text(json.dumps({"home": {"enabled": True}, "social": {"enabled": True}}))
    assert P.call_tool("social", "home", {"view": "camera_ctl", "do": "goto", "name": "street"}) == "plugin code ran" and installed == []


def test_a_failing_controller_gives_a_plain_refusal_not_a_crash(installed, monkeypatch):
    monkeypatch.setattr(P, "_watch_controller", lambda a: (_ for _ in ()).throw(RuntimeError("boom")))
    out = json.loads(P.call_tool("home", "home", {"view": "camera_ctl", "do": "release"}))
    assert out["ok"] is False and "RuntimeError" in out["why"]


def test_echos_own_chat_tool_path_has_no_camera_hook():
    """Echo's chat reaches plugins through run_plugin (core/tools.py), never through call_tool, so it can't press a camera button."""
    import inspect
    src = inspect.getsource(P.run_plugin)
    assert "camera_ctl" not in src and "_watch_controller" not in src
