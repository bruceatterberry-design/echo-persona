"""Bridge rev g, Mac side (2026-11-13): core/towerstatus.py, the offline banner, the `_tower` hand-over to plugins, and the
intelligence-hub's Tower text. No real bridge, no real Tower: every call goes through a fake `post(payload, timeout)`."""
import importlib.util
import json
import sys
import uuid
from pathlib import Path

import pytest

from core import plugins as P, towerstatus as TS

HUB_DIR = Path.home() / "newtricks" / "plugins" / "intelligence-hub"
CAP = {"id": "hub.models", "plugin": "intelligence-hub", "label": "Tower models and GPU", "vram_gb": 0.0, "max_runtime_s": 5, "idempotent": True, "sync": True}
HEALTH = {"op": "health", "status": "ok", "version": "0.1.0", "gpu": {"name": "AMD Radeon RX 6700", "vram_total_gb": 9.98, "vram_free_gb": 8.94, "holder": "idle"}, "jobs_running": 0}
MODELS = {"gpu": {"name": "AMD Radeon RX 6700", "vram_total_gb": 9.98, "vram_free_gb": 8.94, "holder": "idle", "budget_gb": 8.5}, "runtimes": ["ollama"],
          "models": [{"name": "Gemma 4 12B", "runtime": "ollama", "format": "gguf", "quant": "Q4_K_M", "size_gb": 7.14, "loaded": True},
                     {"name": "Qwen3.5 9B", "runtime": "ollama", "format": "gguf", "quant": "Q4_K_M", "size_gb": 5.75, "loaded": False}]}
OFFLINE = {"status": "unavailable", "reason_code": "offline"}


class Bridge:
    """A fake bridge: records every request, answers from `replies` by op (a dict, or an exception to raise)."""
    def __init__(self, **replies):
        self.replies, self.calls = {"health": HEALTH, "discover": {"op": "discover", "status": "ok", "capabilities": [CAP]}} | replies, []

    def __call__(self, payload, timeout):
        self.calls.append((payload, timeout))
        r = self.replies.get(payload["op"])
        if isinstance(r, Exception):
            raise r
        return r(payload) if callable(r) else r

    def ops(self):
        return [p["op"] for p, _ in self.calls]


# ---------------------------------------------------------------- core/towerstatus.get
def test_online_when_health_answers_and_capabilities_come_from_discover():
    b = Bridge()
    v = TS.get(now=100.0, fetch=b)
    assert v["online"] is True and v["name"] == "AMD Radeon RX 6700" and v["reason"] == ""
    assert v["capabilities"] == [{k: CAP[k] for k in ("id", "plugin", "label", "vram_gb", "max_runtime_s", "idempotent", "sync")}]
    assert b.ops() == ["health", "discover"]


def test_health_cached_5s_discover_cached_60s():
    b = Bridge()
    TS.get(now=100.0, fetch=b); TS.get(now=104.0, fetch=b)
    assert b.ops() == ["health", "discover"]                       # inside 5 s: nothing asked again
    TS.get(now=106.0, fetch=b)
    assert b.ops() == ["health", "discover", "health"]             # health again, discover still cached
    TS.get(now=161.0, fetch=b)
    assert b.ops() == ["health", "discover", "health", "health", "discover"]


def test_never_blocks_longer_than_the_old_1_5_seconds_and_discover_only_when_online():
    b = Bridge()
    TS.get(now=100.0, fetch=b)
    assert all(t <= 1.5 for _, t in b.calls)
    off = Bridge(health=OFFLINE)
    TS._cache.update(at=0.0, v=None)
    TS.get(now=500.0, fetch=off)
    assert off.ops() == ["health"]                                  # offline: discover is never asked


def test_offline_reasons_are_the_real_ones():
    cases = [(OFFLINE, "offline", "offline"), ({"status": "unavailable", "reason_code": "not_installed"}, "not_installed", "no NewTricks"),
             ({"status": "busy", "reason_code": "game", "reason": "A game is running."}, "game", "busy"),
             (OSError("refused"), "bridge", "OSError")]
    for reply, code, word in cases:
        TS._cache.update(at=0.0, v=None)
        v = TS.get(now=1000.0, fetch=Bridge(health=reply))
        assert v["online"] is False and v["capabilities"] == [] and word in v["reason"], (reply, v)
        assert v["reason_code"] == code


def test_last_known_capabilities_survive_the_tower_going_away():
    TS.get(now=100.0, fetch=Bridge())
    v = TS.get(now=200.0, fetch=Bridge(health=OFFLINE))
    assert v["online"] is False and v["capabilities"] == [] and v["last_capabilities"] == ["Tower models and GPU"]


def test_a_failed_discover_keeps_the_last_list():
    TS.get(now=100.0, fetch=Bridge())
    v = TS.get(now=200.0, fetch=Bridge(discover=OSError("slow")))
    assert v["online"] is True and [c["id"] for c in v["capabilities"]] == ["hub.models"]


def test_get_never_raises():
    assert TS.get(now=1.0, fetch=lambda p, t: "not a dict")["online"] is False


# ---------------------------------------------------------------- the banner builder
LOCAL = {"label": "Fit check", "where": ["local"]}
TOWER = {"label": "Tower models and GPU", "where": ["tower"]}
OFF = {"online": False, "reason_code": "offline", "last_capabilities": []}


def test_banner_names_what_works_and_what_is_unavailable():
    t = TS.banner(OFF, [LOCAL, {"label": "Find models", "where": ["cloud"]}, TOWER])
    assert t.splitlines() == ["TOWER OFFLINE", "Echo is operating locally. Still working: Fit check, Find models.",
                              "Temporarily unavailable: Tower models and GPU. They return by themselves when the Tower is back."]


def test_banner_is_honest_when_nothing_needs_the_tower():
    t = TS.banner(OFF, [LOCAL])
    assert "Temporarily unavailable" not in t and "Nothing you have loaded needs the Tower" in t
    assert "vision" not in TS.banner(OFF, []).lower() and "specialist" not in TS.banner(OFF, []).lower()


def test_banner_uses_the_last_known_tower_list_and_does_not_repeat_labels():
    t = TS.banner(OFF | {"last_capabilities": ["Tower models and GPU", "Big vision"]}, [TOWER])
    assert t.splitlines()[2].count("Tower models and GPU") == 1 and "Big vision" in t


def test_banner_mixed_capability_still_works_offline_and_empty_when_online():
    assert "Mixed" in TS.banner(OFF, [{"label": "Mixed", "where": ["local", "tower"]}]).splitlines()[1]
    assert TS.banner({"online": True}, [TOWER]) == ""
    assert TS.banner(OFF | {"reason_code": "not_installed"}, []).startswith("TOWER HAS NO NEWTRICKS")
    assert "and 2 more" in TS.banner(OFF, [{"label": f"L{i}", "where": ["local"]} for i in range(6)])


def test_view_carries_the_banner_only_while_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "DIR", tmp_path)
    assert "Echo is operating locally." in P.view(OFF)["tower"]["banner"]
    assert "banner" not in P.view({"online": True})["tower"]


# ---------------------------------------------------------------- towerstatus.models (what plugins get)
def test_models_asks_with_no_secrets_a_fresh_uuid4_and_an_empty_input():
    seen = []
    def post(payload, timeout):
        seen.append((payload, timeout))
        return {"op": "submit", "status": "ok", "state": "done", "result": MODELS}
    v = TS.models(now=100.0, post=post)
    payload, timeout = seen[0]
    assert set(payload) == {"op", "job_id", "capability", "input"} and payload["op"] == "submit" and payload["capability"] == "hub.models" and payload["input"] == {}
    assert uuid.UUID(payload["job_id"]).version == 4 and timeout == TS.MODELS_TIMEOUT == 6.0
    assert v["available"] is True and v["gpu"]["budget_gb"] == 8.5 and len(v["models"]) == 2


def test_models_cached_60s_then_a_new_job_id():
    seen = []
    def post(payload, timeout):
        seen.append(payload["job_id"])
        return {"status": "ok", "state": "done", "result": MODELS}
    TS.models(now=100.0, post=post); TS.models(now=159.0, post=post)
    assert len(seen) == 1
    TS.models(now=161.0, post=post)
    assert len(seen) == 2 and seen[0] != seen[1]


@pytest.mark.parametrize("reply", [{"status": "busy", "reason_code": "game"}, {"status": "ok", "state": "queued"}, {"status": "ok", "state": "running", "result": MODELS},
                                   {"status": "error"}, {"status": "ok", "state": "done", "result": "not an object"}])
def test_anything_but_an_immediate_done_is_tower_busy_and_never_polled(reply):
    calls = []
    v = TS.models(now=1.0, post=lambda p, t: calls.append(p["op"]) or reply)
    assert v == {"available": False, "reason": "tower busy"} and calls == ["submit"]


def test_models_unavailable_and_unreachable_give_a_reason():
    v = TS.models(now=1.0, post=lambda p, t: OFFLINE)
    assert v["available"] is False and "offline" in v["reason"].lower()
    TS._models.update(at=-1e9, v=None)
    v = TS.models(now=1.0, post=lambda p, t: (_ for _ in ()).throw(OSError("x")))
    assert v["available"] is False and "reached" in v["reason"]
    TS._models.update(at=-1e9, v=None)
    assert TS.models(now=1.0, post=lambda p, t: {"status": "ok", "state": "done", "result": {"x": "y" * 30000}})["available"] is False   # over 16 KB


def test_a_failure_is_retried_sooner_than_a_success():
    n = []
    def post(payload, timeout):
        n.append(1)
        return OFFLINE if len(n) == 1 else {"status": "ok", "state": "done", "result": MODELS}
    assert TS.models(now=100.0, post=post)["available"] is False
    assert TS.models(now=110.0, post=post)["available"] is False and len(n) == 1       # 10 s later: still cached
    assert TS.models(now=116.0, post=post)["available"] is True and len(n) == 2        # after 15 s: asks again


# ---------------------------------------------------------------- `_tower` reaches only the plugins that declare a Tower capability
def install(tmp_path, pid, caps, secrets=()):
    d = tmp_path / "installed" / pid
    d.mkdir(parents=True)
    man = {"id": pid, "name": pid, "version": "1", "description": "x", "capabilities": [{"id": f"c{i}", "label": f"Cap {i}", "where": w} for i, w in enumerate(caps)],
           "tools": [{"name": "peek", "description": "peek", "params": {}, "required": []}], "secrets": list(secrets)}
    (d / "plugin.json").write_text(json.dumps(man))
    (d / "plugin.py").write_text("import json\ndef run(tool, args):\n    return json.dumps({'keys': sorted(args), 'tower': args.get('_tower'), 'secrets': args.get('_secrets')})\n")
    return d


def run(pid):
    d = P.DIR / "installed" / pid
    out = P.run_plugin(pid, "peek", {}, runner=[sys.executable, "-I", str(Path(P.__file__).with_name("plugin_runner.py")), str(d)], ui=True)
    return json.loads(out)


@pytest.fixture
def plugins_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "DIR", tmp_path)
    return tmp_path


def test_only_tower_plugins_get_tower_data(plugins_dir, monkeypatch):
    install(plugins_dir, "needs", [["local"], ["tower"]])
    install(plugins_dir, "plain", [["local"], ["cloud"]])
    calls = []
    monkeypatch.setattr(TS, "_post", lambda p, t: calls.append(p) or {"status": "ok", "state": "done", "result": MODELS})
    assert P.needs_tower("needs") and not P.needs_tower("plain") and not P.needs_tower("missing")
    got = run("needs")
    assert got["tower"]["available"] is True and got["tower"]["gpu"]["budget_gb"] == 8.5 and "_tower" in got["keys"]
    plain = run("plain")
    assert "_tower" not in plain["keys"] and len(calls) == 1                         # a plugin without a Tower capability never causes a bridge call


def test_unavailable_fallback_and_cache(plugins_dir, monkeypatch):
    install(plugins_dir, "needs", [["tower"]])
    calls = []
    monkeypatch.setattr(TS, "_post", lambda p, t: calls.append(p) or OFFLINE)
    got = run("needs")
    assert got["tower"]["available"] is False and "offline" in got["tower"]["reason"].lower()
    run("needs")
    assert len(calls) == 1                                                          # the second call used the cache


def test_the_bridge_request_holds_no_secret_and_the_plugin_still_gets_its_own(plugins_dir, monkeypatch):
    install(plugins_dir, "needs", [["tower"]], secrets=["hf_token"])
    (plugins_dir / "loaded.json").write_text(json.dumps({"needs": {"enabled": True}}))
    P.secret_set("needs", "hf_token", "hf_SECRETVALUE123")
    calls = []
    monkeypatch.setattr(TS, "_post", lambda p, t: calls.append(p) or {"status": "ok", "state": "done", "result": MODELS})
    got = run("needs")
    assert "SECRETVALUE" not in json.dumps(calls) and set(calls[0]) == {"op", "job_id", "capability", "input"}
    assert got["secrets"] == {"hf_token": "hf_SECRETVALUE123"}                      # the plugin still has its token
    assert "SECRETVALUE" not in json.dumps(got["tower"])


def test_a_dead_bridge_never_breaks_a_plugin_call(plugins_dir):
    install(plugins_dir, "needs", [["tower"]])
    got = run("needs")                                                              # conftest makes every bridge call fail
    assert got["tower"]["available"] is False


# ---------------------------------------------------------------- the intelligence-hub plugin
needs_hub = pytest.mark.skipif(not (HUB_DIR / "plugin.py").is_file(), reason="~/newtricks isn't here")


def hub():
    spec = importlib.util.spec_from_file_location("hub_plugin_rollout", HUB_DIR / "plugin.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@needs_hub
def test_hub_manifest_declares_the_tower_capability():
    m = P.valid_manifest(json.loads((HUB_DIR / "plugin.json").read_text()), "intelligence-hub")
    cap = next(c for c in m["capabilities"] if c["id"] == "hub.models")
    assert cap["label"] == "Tower models and GPU" and cap["where"] == ["tower"] and cap["offline"] is False


@needs_hub
def test_hub_fit_says_where_a_too_big_model_could_run():
    H = hub()
    big = 24e9          # 14.4 GB at 4-bit: too big for a 16 GB Mac (limit 9.6)
    assert "Fits on the Tower (about 14.4 GB at 4-bit)" in H.fit(int(big), 16.0, 4.0, {"available": True, "gpu": {"budget_gb": 20}})["text"]
    assert "too big for the Tower too" in H.fit(int(big), 16.0, 4.0, {"available": True, "gpu": {"budget_gb": 8.5}})["text"]
    now = H.fit(int(big), 16.0, 4.0)["text"]
    assert now == "Needs about 14.4 GB even at 4-bit: too big for this 16 GB Mac. Better on the Tower or hosted."
    assert H.fit(int(big), 16.0, 4.0, {"available": False, "reason": "tower busy"})["text"] == now           # unavailable: today's wording
    assert H.fit(int(2e9), 16.0, 8.0, {"available": True, "gpu": {"budget_gb": 8.5}})["verdict"] == "easy"       # small models are untouched


@needs_hub
def test_hub_local_text_lists_the_towers_models_or_says_why_not():
    H = hub()
    d = {"ram_gb": 16.0, "installed": [{"name": "qwen:9b", "gb": 6.6}], "loaded": [], "headroom_gb": 5.0}
    t = H.text_local(d, MODELS | {"available": True})
    assert "Gemma 4 12B (Q4_K_M, 7.14 GB, loaded)" in t and "Qwen3.5 9B (Q4_K_M, 5.75 GB)" in t and "RX 6700" in t and "8.5 GB" in t
    assert "aren't visible to me yet" not in t
    off = H.text_local(d, {"available": False, "reason": "The Tower is offline (it isn't answering the bridge)."})
    assert "not visible right now" in off and "offline" in off
    assert "right now" in H.text_local(d)                                                                          # an older core hands over nothing


@needs_hub
def test_hub_run_passes_the_tower_answer_through(monkeypatch):
    H = hub()
    monkeypatch.setattr(H, "mac_ram_gb", lambda: 16.0)
    monkeypatch.setattr(H, "ollama", lambda path: {"models": []})
    out = H.run("local", {"_tower": MODELS | {"available": True}})
    assert "Gemma 4 12B" in out and "_tower" not in out
