"""Mesh offload prototype: Echo's lean-assist side request on the owner's own Mesh computers, with the real Mesh coordinator and a fake worker computer."""
import json, sys, tempfile, threading, time
from pathlib import Path
from unittest import mock
import pytest

sys.path.insert(0, str(Path.home() / "echo-mesh"))
from mesh.coordinator import Coordinator   # noqa: E402
from core import leanassist, meshoffload   # noqa: E402

GOOD = json.dumps({"kind": "arithmetic", "expression": "12*7-5", "premises": [], "conclusion": ""})


@pytest.fixture()
def rig(monkeypatch):
    tmp = tempfile.TemporaryDirectory(); root = Path(tmp.name)
    (root / "config").mkdir()
    (root / "config" / "entities.json").write_text(json.dumps({"self": "the owner", "echo": "Echo", "entities": [
        {"name": "the loved one", "aliases": ["Laurie"]}, {"name": "the owner", "aliases": ["the owner"]}]}))
    c = Coordinator(str(root / "mesh"), coord_port=0, admin_port=0, beacon_port=0, bind="127.0.0.1").start()
    node = c.enroll(c.new_pairing_code("compute"), "worker", {"ollama": {"models": ["qwen2.5-coder:7b"]}})
    c.store.x("UPDATE nodes SET last_seen=? WHERE id=?", (time.time() + 600, node["node_id"]))        # looks online for the whole test
    state = {"reply": GOOD, "delay": 0.0, "stop": False, "jobs": []}

    def worker():
        row = lambda: c.store.one("SELECT * FROM nodes WHERE id=?", (node["node_id"],))      # noqa: E731
        while not state["stop"]:
            job = c._claim(row())
            if job:
                state["jobs"].append(job)
                time.sleep(state["delay"])
                c.job_result(row(), job["id"], True, {"response": state["reply"], "seconds": 0.1}, None)
            time.sleep(0.02)
    th = threading.Thread(target=worker, daemon=True); th.start()
    cfg = {"enabled": True, "admin": f"http://127.0.0.1:{c.ports[1]}", "token_file": str(root / "mesh" / "client.token"), "models": {"lean_formalize": ["qwen2.5-coder:7b"]}, "max_wait_s": 3.0}
    (root / "config" / "meshoffload.json").write_text(json.dumps(cfg))
    off = meshoffload.MeshOffload(root)
    monkeypatch.setattr(meshoffload, "offload", off)
    r = type("R", (), {})(); r.c, r.root, r.off, r.state, r.cfg = c, root, off, state, cfg
    yield r
    state["stop"] = True; th.join(2); c.shutdown(); tmp.cleanup()


def local_would_answer():
    """Patch the Mac-side call: if it is used, the test sees it."""
    resp = mock.Mock(); resp.raise_for_status = lambda: None
    resp.json = lambda: {"message": {"content": json.dumps({"kind": "none", "expression": "", "premises": [], "conclusion": ""})}}
    fake_httpx = mock.Mock(); fake_httpx.post.return_value = resp
    patch = mock.patch.object(leanassist, "httpx", fake_httpx)          # only lean-assist's copy of the name: the offload's own HTTP calls stay real
    patch.start_orig = patch.start
    class Ctx:
        def __enter__(self): patch.start(); return fake_httpx.post
        def __exit__(self, *a): patch.stop()
    return Ctx()


def test_the_shipped_config_is_on_and_one_at_a_time():
    cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "meshoffload.json").read_text())
    assert cfg["enabled"] is True and cfg["max_concurrent"] == 1
    assert meshoffload.DEFAULTS["enabled"] is True and meshoffload.DEFAULTS["max_concurrent"] == 1


def test_with_no_config_file_at_all_it_is_still_on_but_harmless_when_the_mesh_is_not_there(tmp_path, monkeypatch):
    monkeypatch.setitem(meshoffload.DEFAULTS, "admin", "http://127.0.0.1:1")      # keep the test away from the real, running mesh
    off = meshoffload.MeshOffload(tmp_path)                              # no config, no mesh
    assert off.enabled() is True
    t0 = time.time(); assert off.generate("lean_formalize", "x") is None
    assert time.time() - t0 < 3 and off.stats()["counts"] == {"fallback_mesh_down": 1}


def test_the_environment_switch_turns_it_off(rig, monkeypatch):
    monkeypatch.setenv("ECHO_MESHOFFLOAD", "0")
    assert rig.off.enabled() is False


def test_one_at_a_time_a_second_request_goes_straight_to_the_mac(rig):
    rig.state["delay"] = 0.8
    results = {}
    def first(): results["a"] = rig.off.generate("lean_formalize", "What is 6 times 7?")
    th = threading.Thread(target=first); th.start(); time.sleep(0.3)
    t0 = time.time(); results["b"] = rig.off.generate("lean_formalize", "What is 2 plus 2?")
    assert results["b"] is None and time.time() - t0 < 0.5               # did not wait in line
    th.join(5); assert results["a"] == GOOD
    assert rig.off.stats()["counts"] == {"offloaded": 1, "fallback_busy": 1}
    assert rig.off.generate("lean_formalize", "What is 3 plus 3?") == GOOD   # and the slot is free again afterwards


def test_switched_off_means_the_mac_does_it_exactly_as_before(rig):
    (rig.root / "config" / "meshoffload.json").write_text(json.dumps({**rig.cfg, "enabled": False})); rig.off._cfg_at = 0
    with local_would_answer() as m:
        assert leanassist.formalize("http://x", "m", "What is 12*7-5?")["kind"] == "none"
    assert m.called and rig.state["jobs"] == []


def test_on_the_mesh_answers_and_the_mac_is_not_asked(rig):
    with local_would_answer() as m:
        p = leanassist.formalize("http://x", "m", "A box holds 12 eggs. I have 7 boxes and break 5. How many are left?")
    assert p["expression"] == "12*7-5" and not m.called
    assert rig.off.stats()["counts"] == {"offloaded": 1}
    job = rig.state["jobs"][0]
    assert job["payload"]["model"] == "qwen2.5-coder:7b" and "Reply with the JSON object only." in job["payload"]["prompt"]
    row = rig.c.store.one("SELECT project, ext_ok FROM jobs")
    assert (row["project"], row["ext_ok"]) == ("echo-offload", 0)                  # never an outside computer


@pytest.mark.parametrize("text", ["the loved one has 24 apples and gives away 5. How many are left?", "the owner bought 3 pens at 2 dollars each. Total?", "I have 24 students and 3 are absent. How many are here?",
                                  "Call 555-555-0100 then add 2 plus 2", "email me at a@b.com what is 2 plus 2", "My teacher said 6 times 7?"])
def test_private_text_never_leaves_the_mac(rig, text):
    with local_would_answer() as m:
        leanassist.formalize("http://x", "m", text)
    assert m.called and rig.state["jobs"] == [] and rig.c.store.one("SELECT COUNT(*) c FROM jobs")["c"] == 0
    assert rig.off.stats()["counts"] == {"kept_home": 1}


def test_a_slow_mesh_falls_back_to_the_mac(rig):
    rig.state["delay"] = 1.5; rig.cfg["max_wait_s"] = 0.4
    (rig.root / "config" / "meshoffload.json").write_text(json.dumps(rig.cfg)); rig.off._cfg_at = 0
    t0 = time.time()
    with local_would_answer() as m:
        assert leanassist.formalize("http://x", "m", "What is 6 times 7?")["kind"] == "none"
    assert m.called and time.time() - t0 < 2.5 and rig.off.stats()["counts"] == {"fallback_slow": 1}


def test_nonsense_from_the_mesh_falls_back(rig):
    for bad in ("I cannot help with that", '{"kind": "banana"}', "{not json}"):
        rig.state["reply"] = bad
        with local_would_answer() as m:
            assert leanassist.formalize("http://x", "m", "What is 6 times 7?")["kind"] == "none"
        assert m.called


def test_mesh_down_or_model_missing_costs_nothing_and_falls_back(rig):
    rig.cfg["admin"] = "http://127.0.0.1:1"
    (rig.root / "config" / "meshoffload.json").write_text(json.dumps(rig.cfg)); rig.off._cfg_at = 0
    t0 = time.time()
    with local_would_answer() as m:
        assert leanassist.formalize("http://x", "m", "What is 6 times 7?")["kind"] == "none"
    assert m.called and time.time() - t0 < 3 and rig.off.stats()["counts"] == {"fallback_mesh_down": 1}
    rig.cfg.update(admin=f"http://127.0.0.1:{rig.c.ports[1]}", models={"lean_formalize": ["not-installed:1b"]})
    (rig.root / "config" / "meshoffload.json").write_text(json.dumps(rig.cfg)); rig.off._cfg_at = 0; rig.off._status_at = 0
    with local_would_answer() as m:
        leanassist.formalize("http://x", "m", "What is 6 times 7?")
    assert m.called and rig.off.stats()["counts"]["fallback_no_model"] == 1


def test_a_missing_token_file_is_just_a_fallback(rig):
    rig.cfg["token_file"] = str(rig.root / "nope.token")
    (rig.root / "config" / "meshoffload.json").write_text(json.dumps(rig.cfg)); rig.off._cfg_at = 0
    with local_would_answer() as m:
        assert leanassist.formalize("http://x", "m", "What is 6 times 7?")["kind"] == "none"
    assert m.called
