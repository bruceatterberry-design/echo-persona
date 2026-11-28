"""Orchestrator step 2.2: resource budget + placement. All probes faked; no network, no model, no Tower."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def R(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve.orchestrator import resources
    return resources


def snap(free=60, sched="allowed", reason=None, running=(), core=True, ollama=True, tower=True, gpu="AMD Radeon RX 6700"):
    return {"mac": {"reachable": True, "free_percent": free, "total_gb": 16},
            "scheduler": ({"reachable": True, "background": sched, "reason": reason, "running": list(running), "memory_free_percent": free, "min_free_percent": 10, "manual_pause": None}
                          if core else {"reachable": False, "why": "core down"}),
            "ollama": {"reachable": ollama, "resident": [{"name": "qwen3.5:9b", "size_gb": 4.8}] if ollama else [], "resident_gb": 4.8 if ollama else 0.0},
            "tower": {"online": tower, "reason": "" if tower else "no answer", "trusted_gpu": gpu}}


def B(R, **kw):
    return R.budget(snap(**kw), cfg={"tower": {"use": True}}, allowed=True)


def test_everything_free(R):
    b = B(R)
    assert b["local"]["available"] and b["tower"]["available"] and b["memory"]["pressure"] == "ok" and b["degraded"] == []
    assert b["tower"]["vram_budget_gb"] == 10.0                       # the owner: the 10 GB card


def test_conversation_blocks_local_model(R):
    b = B(R, sched="waiting", reason="conversation")
    assert not b["local"]["available"] and "conversation" in b["local"]["why"]
    assert R.place({"needs_model": True, "prefers": "any"}, b)["where"] == "tower"      # Tower free while the Mac talks


def test_core_unreachable_is_conservative_for_models_not_for_light_work(R):
    b = B(R, core=False)
    assert not b["local"]["available"] and "nobody is talking" in b["local"]["why"]
    assert R.place({"needs_model": False}, b)["where"] == "local"
    assert R.place({"prefers": "local"}, b)["where"] == "tower"           # model work moves to the Tower while the Mac can't be verified free


def test_fallback_can_be_forbidden_per_task(R):
    b = B(R, sched="waiting", reason="conversation")
    assert R.place({"prefers": "local", "tower_ok": False}, b)["where"] == "deferred"
    assert R.place({"prefers": "local"}, b)["degraded"] is True


def test_memory_pressure_levels(R):
    assert B(R, free=60)["memory"]["pressure"] == "ok"
    assert B(R, free=15)["memory"]["pressure"] == "low"
    assert B(R, free=10)["memory"]["pressure"] == "critical"
    crit = B(R, free=8)
    assert not crit["local"]["available"]
    assert R.place({"needs_model": False}, crit)["where"] == "deferred"          # nothing starts at critical
    low = B(R, free=15)
    assert R.place({"needs_model": True, "mem_gb": 2, "prefers": "local", "tower_ok": False}, low)["where"] == "deferred"     # heavy local waits when low
    assert R.place({"needs_model": True, "mem_gb": 2, "prefers": "local"}, low)["where"] == "tower"                          # ...or goes to the Tower
    assert R.place({"needs_model": True, "mem_gb": 0.2, "prefers": "local"}, low)["where"] == "local"


def test_tower_offline_falls_back_to_mac_then_defers(R):
    b = B(R, tower=False)
    p = R.place({"prefers": "tower"}, b)
    assert p["where"] == "local" and p["degraded"] and "Tower unavailable" in p["why"]
    b2 = B(R, tower=False, sched="waiting", reason="conversation")
    p2 = R.place({"prefers": "tower"}, b2)
    assert p2["where"] == "deferred" and "tower:" in p2["why"] and "local:" in p2["why"]       # not lost, with both reasons
    assert any("Tower offline" in d for d in b["degraded"])


def test_tower_vram_limit_is_10gb(R):
    b = B(R)
    assert R.place({"prefers": "tower", "vram_gb": 9.5}, b)["where"] == "tower"
    big = R.place({"prefers": "tower", "vram_gb": 11, "local_ok": False}, b)
    assert big["where"] == "deferred" and "10 GB" in big["why"]
    b12 = R.budget(snap(), cfg={"tower": {"use": True, "vram_gb": 12}}, allowed=True)
    assert R.place({"prefers": "tower", "vram_gb": 11}, b12)["where"] == "tower"      # configurable, default stays 10


def test_untrusted_tower_gpu_is_not_used(R):
    b = B(R, gpu=None)
    assert not b["tower"]["available"] and "identity" in b["tower"]["why"]


def test_tower_use_switched_off(R):
    b = R.budget(snap(), cfg={"tower": {"use": False}}, allowed=True)
    assert not b["tower"]["available"] and "switched off" in b["tower"]["why"]


def test_closed_gate_starts_nothing(R):
    b = R.budget(snap(), cfg={"tower": {"use": True}}, allowed=False)
    assert not b["new_tasks_allowed"] and b["degraded"][0].startswith("Echo Evolve is closed")
    assert R.place({"needs_model": False}, b)["where"] == "deferred"


def test_background_job_running_makes_local_busy(R):
    b = B(R, sched="running", running=["summaries"])
    assert not b["local"]["available"] and "summaries" in b["local"]["why"]


def test_ollama_down_means_no_local_model(R):
    b = B(R, ollama=False)
    assert not b["local"]["available"]


def test_snapshot_survives_failing_probes(R):
    def boom():
        raise RuntimeError("x")
    s = R.snapshot({"mac": boom, "scheduler": boom, "ollama": boom, "tower": boom})
    assert all(s[k].get("reachable") is False or s[k].get("online") is False for k in ("mac", "scheduler", "ollama", "tower"))
    b = R.budget(s, cfg={"tower": {"use": True}}, allowed=True)
    assert not b["local"]["available"] and not b["tower"]["available"]
    assert R.place({"prefers": "any"}, b)["where"] == "deferred"


def test_module_is_read_only_and_does_not_touch_reply_path():
    src = (Path(__file__).resolve().parents[1] / "evolve" / "orchestrator" / "resources.py").read_text()
    assert "POST" not in src and "httpx.post" not in src and "write_text" not in src


# ---------- Tower budget = the lowest of configured, bridge and GPU total (the owner, 2026-11-17) ----------
def with_bridge(**kw):
    s = snap()
    s["tower"].update(kw)
    return s


CFG10 = {"tower": {"use": True}}


@pytest.mark.parametrize("cfg,tow,expect,by", [
    ({"tower": {"use": True}}, {}, 10.0, "config"),                                          # nothing reported: the owner's 10 GB
    ({"tower": {"use": True}}, {"bridge_budget_gb": 8.5, "vram_total_gb": 9.98}, 8.5, "bridge"),     # the real RX 6700 numbers
    ({"tower": {"use": True, "vram_gb": 6}}, {"bridge_budget_gb": 8.5}, 6.0, "config"),      # a lower configured figure wins
    ({"tower": {"use": True}}, {"bridge_budget_gb": 12}, 10.0, "config"),                    # a higher bridge figure never raises it
    ({"tower": {"use": True}}, {"vram_total_gb": 9.98}, 9.98, "gpu"),                         # only the card's total is known
    ({"tower": {"use": True}}, {"bridge_budget_gb": None, "vram_total_gb": 0}, 10.0, "config"),
    ({"tower": {"use": True}}, {"bridge_budget_gb": -3, "vram_total_gb": "n/a"}, 10.0, "config"),
])
def test_tower_budget_is_the_lowest_known_figure(R, cfg, tow, expect, by):
    b = R.tower_budget(cfg, tow)
    assert b["budget_gb"] == expect and b["limited_by"] == by and b["configured_gb"] == cfg["tower"].get("vram_gb", 10.0)
    assert R.tower_vram_gb(cfg, tow) == expect


def test_a_task_is_placed_by_the_effective_budget(R):
    b = R.budget(with_bridge(bridge_budget_gb=8.5, vram_total_gb=9.98), cfg=CFG10, allowed=True)
    assert b["tower"]["vram_budget_gb"] == 8.5 and b["tower"]["limited_by"] == "bridge" and b["tower"]["bridge_budget_gb"] == 8.5 and b["tower"]["configured_gb"] == 10.0
    assert "limited by the bridge" in b["tower"]["why"] and "configured 10 GB" in b["tower"]["why"]
    assert R.place({"prefers": "tower", "vram_gb": 8.0}, b)["where"] == "tower"
    nine = R.place({"prefers": "tower", "vram_gb": 9.0, "local_ok": False}, b)                # fine under the old 10 GB figure, too big for the bridge's 8.5
    assert nine["where"] == "deferred" and "8.5 GB" in nine["why"]
    assert R.place({"prefers": "tower", "vram_gb": 9.0}, b)["where"] == "local"                 # with the Mac allowed, it falls back instead of overcommitting the Tower


def test_without_bridge_figures_nothing_changes(R):
    b = R.budget(snap(), cfg=CFG10, allowed=True)
    assert b["tower"]["vram_budget_gb"] == 10.0 and b["tower"]["limited_by"] == "config" and "limited by" not in b["tower"]["why"]


def test_the_view_shows_why_the_budget_is_what_it_is(R):
    from evolve.orchestrator import view
    base = with_bridge(bridge_budget_gb=8.5)
    out = view._resources({k: (lambda v=v: v) for k, v in base.items() if k in ("mac", "scheduler", "ollama", "tower")})          # probes are callables
    assert out["tower"]["vram_budget_gb"] == 8.5 and out["tower"]["limited_by"] == "bridge" and out["tower"]["configured_gb"] == 10.0


def test_the_bridge_lookup_never_stalls_a_status_check(R, monkeypatch):
    import time
    from core import towerstatus
    monkeypatch.setattr(towerstatus, "models", lambda: {"available": True, "gpu": {"budget_gb": 8.5, "vram_total_gb": 9.98}})
    assert R._bridge_gpu() == {"budget_gb": 8.5, "vram_total_gb": 9.98}
    monkeypatch.setattr(towerstatus, "models", lambda: {"available": False, "reason": "off"})
    assert R._bridge_gpu() == {}
    monkeypatch.setattr(towerstatus, "models", lambda: (_ for _ in ()).throw(RuntimeError("bridge down")))
    assert R._bridge_gpu() == {}
    monkeypatch.setattr(towerstatus, "models", lambda: time.sleep(1.5) or {"available": True, "gpu": {"budget_gb": 8.5}})
    t0 = time.time()
    assert R._bridge_gpu(timeout=0.1) == {} and time.time() - t0 < 1.0                          # gave up after the limit instead of waiting for the slow bridge


def test_the_tower_probe_carries_the_bridge_figures_only_when_online(R, monkeypatch):
    from core import towerstatus
    monkeypatch.setattr(R, "_bridge_gpu", lambda timeout=None: {"budget_gb": 8.5, "vram_total_gb": 9.98})
    monkeypatch.setattr(towerstatus, "get", lambda: {"online": True, "reason": ""})
    on = R.p_tower()
    assert on["online"] and on["bridge_budget_gb"] == 8.5 and on["vram_total_gb"] == 9.98
    monkeypatch.setattr(towerstatus, "get", lambda: {"online": False, "reason": "off"})
    off = R.p_tower()
    assert off["online"] is False and "bridge_budget_gb" not in off
