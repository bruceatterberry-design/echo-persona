"""Section 10A.4: residency planner. Pure: nothing is loaded or unloaded."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_evolve_model_roles import CLAUDE, EMBED, OLLAMA, TOWER, Q, full, mk  # noqa: F401,E402


@pytest.fixture()
def P(Q):
    full(Q)
    from evolve.models import residency
    return residency


def test_primary_conversation_model_is_protected(Q, P):
    assert OLLAMA in P.protected_models()


def test_already_resident_and_fits(Q, P):
    assert P.plan(OLLAMA, [{"model": OLLAMA, "gb": 4.8}])["action"] == "already_resident"
    r = P.plan(EMBED, [{"model": OLLAMA, "gb": 4.8}], want_gb=0.3)
    assert r["action"] == "load" and r["unloads"] == []


def test_never_unloads_protected_model(Q, P):
    r = P.plan("x", [{"model": OLLAMA, "gb": 4.8}], want_gb=5.0, mac_gb=7.0)
    assert r["action"] == "refuse" and r["unloads"] == [] and OLLAMA in r["protected_blocking"]


def test_unloads_fewest_unprotected_largest_first(Q, P):
    res = [{"model": OLLAMA, "gb": 4.0}, {"model": "a", "gb": 1.0}, {"model": "b", "gb": 2.0}]
    r = P.plan("w", res, want_gb=2.5, mac_gb=7.5)
    assert r["action"] == "load_after_unload" and r["unloads"] == ["b"] and OLLAMA not in r["unloads"]


def test_unknown_size_refused_not_guessed(Q, P):
    mk(Q, "mac:ollama:mystery")
    r = P.plan("mac:ollama:mystery", [])
    assert r["action"] == "refuse" and r["size_basis"] == "unknown"


def test_size_from_registry_estimated_from_disk(Q, P):
    mk(Q, "mac:ollama:big", disk=4.0)
    assert P.size_gb("mac:ollama:big") == (4.6, "estimated from the file size")


def test_memory_pressure_critical_refuses(Q, P):
    assert P.plan("x", [], want_gb=1, pressure="critical")["action"] == "refuse"
    assert P.plan("x", [], want_gb=1, pressure="unknown")["action"] == "refuse"


def test_larger_than_budget_refused_with_alternative(Q, P):
    r = P.plan("x", [], want_gb=9, tower_alternative={"where": "tower"})
    assert r["action"] == "refuse" and r["alternative"] == {"where": "tower"}


def test_tower_budget_used(Q, P):
    assert P.plan(TOWER, [], where="tower", tower_gb=8.5, want_gb=6)["action"] == "load"
    assert P.plan(TOWER, [], where="tower", tower_gb=8.5, want_gb=9)["action"] == "refuse"


def test_plan_for_role_reads_only(Q, P):
    snap = {"ollama": {"resident": [{"name": "qwen3.5:9b-q4_K_M", "size_gb": 4.8}]}, "tower": {}}
    b = {"local": {"available": True, "why": "free"}, "tower": {"available": False, "why": "off", "vram_budget_gb": 8.5}, "memory": {"pressure": "ok"}}
    assert P.plan_for_role("system1", snap, b)["action"] == "already_resident"
    assert P.plan_for_role("evaluation", snap, b)["where"] == "cloud"


def test_source_has_no_load_unload_code():
    src = (Path(__file__).resolve().parents[1] / "evolve/models/residency.py").read_text()
    for bad in ("httpx", "requests", "subprocess", "keep_alive", "/api/generate", "open(", ".write"):
        assert bad not in src
