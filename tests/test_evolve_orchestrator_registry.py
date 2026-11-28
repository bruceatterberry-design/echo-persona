"""Orchestrator step 2.1: registry (operating states, quarantine rules, dependency map) and health. Isolated EVOLVE_ROOT; no model, no network."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def o(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, gate
    from evolve.orchestrator import health, registry
    return type("O", (), dict(registry=registry, health=health, gate=gate, audit=audit))


def test_every_module_listed_with_default_states(o):
    s = o.registry.specs()
    assert {"foundation", "security", "orchestrator", "core.executive", "core.sched"} <= set(s)
    assert o.registry.state_of("orchestrator")["state"] == "background"   # foundation -> background
    assert o.registry.state_of("social")["state"] == "background"
    assert o.registry.state_of("security")["state"] == "active"
    assert o.registry.state_of("core.sched")["state"] == "active"
    assert o.registry.state_of("nope")["state"] is None


def test_dependency_map_has_no_cycles_or_missing(o):
    assert o.registry.cycles() == []
    assert o.registry.missing_dependencies() == {}
    assert "orchestrator" in o.registry.dependents("security")
    assert "curiosity" in o.registry.dependents("dream")
    assert "orchestrator" in o.registry.dependents("core.sched")


def test_cycle_detection_works(o, monkeypatch):
    monkeypatch.setitem(o.registry.DEPS, "foundation", ["orchestrator"])
    assert o.registry.cycles()


def test_state_change_is_logged_and_audited(o):
    r = o.registry.set_state("curiosity", "maintenance", "reindex", "owner")
    assert r == {"ok": True, "module": "curiosity", "old": "background", "new": "maintenance"}
    assert o.registry.state_of("curiosity")["state"] == "maintenance"
    assert o.registry.state_log(1)[0]["by"] == "owner"
    assert any(e["event"] == "orchestrator.state" for e in o.audit.tail(5))
    assert o.audit.verify()["ok"]


def test_orchestrator_cannot_quarantine_or_release(o):
    r = o.registry.set_state("graph", "quarantined", "looks odd", "orchestrator")
    assert not r["ok"] and "supervisor" in r["why"]
    assert o.registry.state_of("graph")["state"] != "quarantined"
    assert o.registry.set_state("graph", "quarantined", "tamper", "supervisor")["ok"]
    r = o.registry.set_state("graph", "active", "fine now", "orchestrator")
    assert not r["ok"] and "recovery" in r["why"]
    assert o.registry.state_of("graph")["state"] == "quarantined"
    assert o.registry.set_state("graph", "active", "PIN recovery", "recovery")["ok"]
    assert any(e["event"] == "orchestrator.state_refused" for e in o.audit.tail(10))


def test_not_built_module_defaults_to_dormant(o, monkeypatch):
    monkeypatch.setattr(o.registry.modules, "MODULES", [{"id": "x", "name": "X", "stage": 9, "status": "not_built", "where": "local", "reuses": []}])
    assert o.registry.state_of("x")["state"] == "dormant"


def test_core_modules_are_observed_not_controlled(o):
    r = o.registry.set_state("core.sched", "dormant", "x", "owner")
    assert not r["ok"] and "observed" in r["why"]


def test_unknown_module_and_state_refused(o):
    assert not o.registry.set_state("nope", "active", "x", "owner")["ok"]
    assert not o.registry.set_state("graph", "sleepy", "x", "owner")["ok"]


def test_supervisor_suspension_makes_every_evolve_module_report_quarantined(o):
    o.gate.suspend("test tamper", by="supervisor")
    assert o.registry.state_of("memory")["state"] == "quarantined"
    assert o.registry.state_of("memory")["why"]
    assert o.registry.state_of("core.sched")["state"] == "active"          # live core is not Evolve's to quarantine
    r = o.registry.set_state("memory", "active", "try", "orchestrator")
    assert not r["ok"]
    r = o.registry.set_state("memory", "active", "try", "owner")
    assert not r["ok"] and "suspended" in r["why"]


def test_health_levels_and_counters(o):
    assert o.health.status_of("memory", "background")["level"] == "unknown"
    o.health.beat("memory", "ok", 12.0, "fine")
    assert o.health.status_of("memory", "background")["level"] == "healthy"
    o.health.beat("memory", "degraded", 30.0, "Tower offline")
    assert o.health.status_of("memory", "background")["level"] == "degraded"
    o.health.beat("memory", "failing", None, "db locked")
    h = o.health.status_of("memory", "background")
    assert h["level"] == "failing" and h["note"] == "db locked"
    c = o.health.counters("memory")
    assert (c["ok_count"], c["degraded_count"], c["fail_count"]) == (1, 1, 1) and c["last_fail_note"] == "db locked"
    with pytest.raises(ValueError):
        o.health.beat("memory", "great")


def test_health_stale_and_idle(o):
    o.health.beat("graph", "ok")
    now = time.time() + 2000
    assert o.health.status_of("graph", "active", now=now)["level"] == "stale"
    assert o.health.status_of("graph", "dormant", now=now)["level"] == "idle"
    assert o.health.status_of("graph", "quarantined", now=now)["level"] == "idle"


def test_probes_never_raise_and_record(o):
    def boom():
        raise RuntimeError("secret detail not shown")
    out = o.health.run_probes({"foundation": lambda: ("ok", "fine"), "dream": boom, "core.towerstatus": lambda: ("degraded", "Tower offline")})
    assert out["dream"]["level"] == "failing" and "RuntimeError" in out["dream"]["note"] and "secret" not in out["dream"]["note"]
    assert o.health.status_of("core.towerstatus", "active")["level"] == "degraded"


def test_snapshot_shape(o):
    o.health.beat("foundation", "ok")
    s = o.registry.snapshot()
    assert s["cycles"] == [] and s["missing_dependencies"] == {}
    row = next(r for r in s["modules"] if r["id"] == "foundation")
    assert row["health"] == "healthy" and "orchestrator" in row["dependents"]
    assert sum(s["by_state"].values()) == len(s["modules"])


def test_orchestrator_not_imported_by_supervisor():
    src = (Path(__file__).resolve().parents[1] / "evolve" / "supervisor.py").read_text()
    assert "orchestrator" not in src
