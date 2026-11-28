"""Orchestrator step 2.6b: the control whitelist. Isolated EVOLVE_ROOT; no model, no network."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def o(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, gate
    from evolve.orchestrator import actions, feedback, registry, tasks
    return type("O", (), dict(actions=actions, feedback=feedback, registry=registry, tasks=tasks, audit=audit, gate=gate))


def test_only_the_whitelist_is_allowed(o):
    for bad in ({"op": "dream_timer"}, {"op": "orch_delete_everything"}, {"op": None}, "orch_engine", None, 5, {}):
        r = o.actions.one(bad)
        assert r["ok"] is False and r["why"] == "not allowed"


def test_engine_switch_needs_a_real_boolean_and_says_the_timer_runs_routines(o):
    for bad in ("yes", 1, None):
        assert o.actions.one({"op": "orch_engine", "on": bad})["ok"] is False
    r = o.actions.one({"op": "orch_engine", "on": True})
    assert r["ok"] and r["running"] is True and "5-minute timer" in r["note"] and o.tasks.engine_state()["running"] is True
    assert o.actions.one({"op": "orch_engine", "on": False})["running"] is False


def test_module_states_never_quarantine_and_live_core_is_observed_only(o):
    assert o.actions.one({"op": "orch_module", "module": "social", "state": "dormant"})["ok"]
    assert o.registry.state_of("social")["state"] == "dormant"
    for state in ("quarantined", "nonsense", None):
        assert o.actions.one({"op": "orch_module", "module": "social", "state": state})["ok"] is False
    assert o.registry.state_of("social")["state"] == "dormant"                                     # unchanged by the refused ones
    assert o.actions.one({"op": "orch_module", "module": "core.sched", "state": "dormant"})["ok"] is False
    assert o.actions.one({"op": "orch_module", "module": "nope", "state": "dormant"})["ok"] is False
    assert o.actions.one({"op": "orch_module", "module": "x" * 80, "state": "dormant"})["ok"] is False


def test_ids_must_be_whole_numbers(o):
    for op in ("orch_dismiss", "orch_dismiss_gap", "orch_queue_gap"):
        for bad in (True, "1", 1.5, 0, -3, 10**12, None):
            assert o.actions.one({"op": op, "id": bad})["ok"] is False


def test_dismissing_a_missing_item_is_refused_and_review_counts_only(o):
    assert o.actions.one({"op": "orch_dismiss", "id": 99})["ok"] is False
    assert o.actions.one({"op": "orch_dismiss_gap", "id": 99})["ok"] is False
    assert o.actions.one({"op": "orch_queue_gap", "id": 99})["ok"] is False
    r = o.actions.one({"op": "orch_review"})
    assert r["ok"] is True and isinstance(r["findings"], int) and set(r) == {"op", "ok", "findings"}


def test_every_change_lands_in_the_audit_chain_and_the_chain_stays_intact(o):
    o.actions.one({"op": "orch_engine", "on": True})
    o.actions.one({"op": "orch_module", "module": "social", "state": "dormant"})
    text = (o.audit.paths.AUDIT).read_text()
    assert "orchestrator.engine" in text and "orchestrator.state" in text and "owner:plugin" in text
    assert o.audit.verify()["ok"] is True


def test_plugin_passes_only_the_allowed_orchestrator_keys():
    import importlib.util, json
    pp = Path.home() / "newtricks" / "plugins" / "echo-evolve" / "plugin.py"
    if not pp.exists():
        pytest.skip("plugin not on this machine")
    spec = importlib.util.spec_from_file_location("evolve_plugin_t", pp)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    got = lambda args: json.loads(m.run("control", args))["_evolve_actions"][0]      # noqa: E731
    assert got({"op": "orch_engine", "on": True}) == {"op": "orch_engine", "on": True}
    assert got({"op": "orch_module", "module": "social", "state": "dormant"}) == {"op": "orch_module", "module": "social", "state": "dormant"}
    assert got({"op": "orch_dismiss", "id": 3}) == {"op": "orch_dismiss", "id": 3}
    assert got({"op": "orch_dismiss", "id": True, "state": "quarantined", "x": 1}) == {"op": "orch_dismiss"}        # bool id, bad state and stray keys are dropped
    assert "on" not in got({"op": "dream_timer", "on": True, "enabled": True, "every_minutes": 30})
