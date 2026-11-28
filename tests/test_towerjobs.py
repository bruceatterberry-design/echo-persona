"""Tower jobs for plugins (Creative Studio images): allow-list, prompt screening, limits, result checks. Fake Tower, no network."""
import base64
import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import towerjobs as TJ  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 2000
ON = {"online": True, "capabilities": [{"id": "studio.image"}]}


class Tower:
    def __init__(self, raw=JPEG, sha=None, state="running"):
        self.raw, self.sha, self.state, self.sent = raw, sha, state, []

    def __call__(self, p, t):
        self.sent.append(p)
        if p["op"] == "submit":
            return {"status": "ok", "state": self.state} if self.state != "busy" else {"status": "busy", "reason_code": "busy"}
        if p["op"] == "status":
            return {"status": "ok", "state": "done"}
        if p["op"] == "result":
            return {"status": "ok", "result": {"image_b64": base64.b64encode(self.raw).decode(), "sha256": self.sha or hashlib.sha256(self.raw).hexdigest(), "model": "m", "seed": 7, "width": 512, "height": 512}}
        return {"status": "ok", "state": "cancelled"}


@pytest.fixture(autouse=True)
def clean():
    TJ._jobs.clear(); TJ._days.clear()


def test_happy_path_and_the_plugin_only_sees_a_checked_picture():
    t = Tower()
    r = TJ.submit("creative-studio", "studio.image", {"prompt": "a red barn in a snowy field at sunrise, photo", "seed": "5", "steps": 99, "extra": "ignored"}, post=t, tower=ON)
    assert r["ok"] and t.sent[0]["input"] == {"prompt": "a red barn in a snowy field at sunrise, photo", "width": 512, "height": 512, "steps": 30, "seed": 5}
    out = TJ.poll("creative-studio", r["job_id"], post=t)
    assert out["state"] == "done" and out["image"].startswith("data:image/jpeg;base64,") and out["meta"]["seed"] == 7
    assert t.sent[-1]["op"] == "cancel"                                   # the Tower's copy is deleted once the Mac has it
    assert TJ.poll("other-plugin", r["job_id"], post=t)["ok"] is False    # only the plugin that asked


def test_refusals_before_anything_is_sent():
    t = Tower()
    S = lambda **a: TJ.submit("creative-studio", "studio.image", {"prompt": "a lake at dawn"} | a, post=t, tower=ON)     # noqa: E731
    assert TJ.submit("dice-roller", "studio.image", {"prompt": "a lake"}, post=t, tower=ON)["ok"] is False               # not on the allow-list
    assert TJ.submit("creative-studio", "evolve.research", {"prompt": "a lake"}, post=t, tower=ON)["ok"] is False
    assert TJ.submit("creative-studio", "studio.image", {"prompt": "a lake"}, post=t, tower={"online": True, "capabilities": []})["reason_code"] == "not_offered"
    for bad in ({"prompt": "x"}, {"prompt": "a nude figure"}, {"prompt": "the loved one's students in the classroom"}, {"width": 1024}, {"height": "tall"}):
        assert S(**bad)["ok"] is False, bad
    assert t.sent == []


def test_one_at_a_time_daily_cap_and_busy():
    t = Tower()
    a = TJ.submit("creative-studio", "studio.image", {"prompt": "a lake at dawn"}, post=t, tower=ON)
    assert "One picture at a time" in TJ.submit("creative-studio", "studio.image", {"prompt": "a second lake"}, post=t, tower=ON)["why"]
    TJ.poll("creative-studio", a["job_id"], post=t)
    assert TJ.submit("creative-studio", "studio.image", {"prompt": "a second lake"}, post=Tower(state="busy"), tower=ON)["reason_code"] == "busy"
    TJ._days[next(iter(TJ._days))] = TJ.MAX_PER_DAY
    assert "today" in TJ.submit("creative-studio", "studio.image", {"prompt": "one more lake"}, post=t, tower=ON)["why"]


@pytest.mark.parametrize("raw,sha", [(b"GIF89a" + b"x" * 100, None), (b"\xff\xd8\xff" + b"x" * 500_000, None), (JPEG, "0" * 64)])
def test_bad_results_are_never_shown(raw, sha):
    t = Tower(raw=raw, sha=sha)
    r = TJ.submit("creative-studio", "studio.image", {"prompt": "a lake at dawn"}, post=t, tower=ON)
    out = TJ.poll("creative-studio", r["job_id"], post=t)
    assert out["ok"] is False and "image" not in out


def test_studio_screen_calls_are_handled_by_the_core_not_plugin_code(tmp_path, monkeypatch):
    import json
    import shutil
    from core import plugins as P
    plug = Path.home() / "newtricks" / "plugins" / "creative-studio"
    if not plug.is_dir():
        pytest.skip("plugin not present")
    monkeypatch.setattr(P, "DIR", tmp_path / "plug")
    dest = P.DIR / "installed" / "creative-studio"
    shutil.copytree(plug, dest, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(P, "_loaded", lambda: {"creative-studio": {"enabled": True}})
    ran = []
    monkeypatch.setattr(P, "run_plugin", lambda *a, **k: ran.append(a) or "{}")
    t = Tower()
    monkeypatch.setattr(TJ.towerstatus, "get", lambda *a, **k: ON)
    monkeypatch.setattr(TJ.towerstatus, "_post", t)
    r = json.loads(P.call_tool("creative-studio", "tower_submit", {"capability": "studio.image", "prompt": "a red barn in a snowy field"}))
    assert r["ok"] and ran == []
    out = json.loads(P.call_tool("creative-studio", "tower_poll", {"job_id": r["job_id"]}))
    assert out["state"] == "done" and out["image"].startswith("data:image/jpeg") and ran == []
    assert json.loads(P.call_tool("creative-studio", "tower_submit", {"capability": "evolve.research", "prompt": "do research for me"}))["ok"] is False     # the Studio can't borrow other abilities


def test_choosing_and_switching_image_models():
    hub = {"available": True, "models": [{"name": "qwen.gguf", "kind": "text"}, {"name": "sd-b.safetensors", "kind": "image", "sizes": [512, 768, 1024]},
                                         {"name": "sd-a.gguf", "kind": "image", "default": True}, {"name": "minilm.onnx", "kind": "embedding"}, {"name": "old-entry.gguf"}]}
    assert [m["name"] for m in TJ.image_models(hub)] == ["sd-a.gguf", "sd-b.safetensors"]                 # only image models, default first
    assert TJ.image_models(hub)[1]["sizes"] == [512, 768]
    t = Tower()
    lst = TJ.submit("creative-studio", "studio.image", {"list": True}, post=t, tower=ON, models=hub)
    assert lst["ok"] and lst["offered"] and len(lst["models"]) == 2 and t.sent == []                       # listing makes no job
    r = TJ.submit("creative-studio", "studio.image", {"prompt": "a lake at dawn", "model": "sd-b.safetensors"}, post=t, tower=ON, models=hub)
    assert r["ok"] and t.sent[0]["input"]["model"] == "sd-b.safetensors"
    TJ.poll("creative-studio", r["job_id"], post=t)
    for bad in ("qwen.gguf", "not-installed.gguf", "../x"):
        assert TJ.submit("creative-studio", "studio.image", {"prompt": "a lake at dawn", "model": bad}, post=t, tower=ON, models=hub)["ok"] is False      # text models and unknown names refused
    r2 = TJ.submit("creative-studio", "studio.image", {"prompt": "a lake at dawn"}, post=t, tower=ON, models=hub)
    assert r2["ok"] and "model" not in t.sent[-1]["input"]                                                  # no choice = the Tower's default
