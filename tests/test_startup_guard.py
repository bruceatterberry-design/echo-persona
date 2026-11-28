import importlib.util, json
from pathlib import Path

spec = importlib.util.spec_from_file_location("startup_guard", Path(__file__).resolve().parents[1] / "scripts" / "startup_guard.py")
G = importlib.util.module_from_spec(spec); spec.loader.exec_module(G)
ALLOW = json.loads((Path(__file__).resolve().parents[1] / "config" / "startup_allow.json").read_text())


def test_only_echo_and_listed_things_stay():
    plan = G.decide([{"name": "Blip", "path": "/Applications/Blip.app"}, {"name": "BetterDisplay", "path": "/Applications/BetterDisplay.app"}],
                    [{"label": "com.echopersona.core", "file": "a"}, {"label": "com.echomesh.coordinator", "file": "b"}, {"label": "com.user.soundbarfix", "file": "c"},
                     {"label": "com.valvesoftware.steamclean", "file": "d"}, {"label": "com.dropbox.updater", "file": "e"}], ALLOW)
    assert [i["name"] for i in plan["login_off"]] == ["Blip"]
    assert [a["label"] for a in plan["agents_off"]] == ["com.valvesoftware.steamclean", "com.dropbox.updater"]
    assert "com.echopersona.core" in plan["kept"] and "BetterDisplay" in plan["kept"] and "com.user.soundbarfix" in plan["kept"]
