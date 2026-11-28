"""Orchestrator step 2.7: the schedule that ticks the engine. Isolated EVOLVE_ROOT; fake probes; no model, no network."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def S(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve.orchestrator import resources, schedule, tasks
    monkeypatch.setattr(tasks.gate, "allowed", lambda: True)
    monkeypatch.setattr(schedule.gate, "allowed", lambda: True)
    monkeypatch.setattr(resources.gate, "allowed", lambda: True)
    monkeypatch.setattr(resources.config, "load", lambda: {"tower": {"use": False}})
    monkeypatch.setattr(tasks, "YIELD_CHECK_S", 0.0)
    return type("S", (), dict(schedule=schedule, tasks=tasks, mp=monkeypatch))


PROBES = {"mac": lambda: {"reachable": True, "free_percent": 60, "total_gb": 16}, "scheduler": lambda: {"state": "allowed"}}


def test_paused_engine_does_nothing_at_all(S):
    r = S.schedule.run(probes=PROBES)
    assert r == {"ran": False, "why": "engine paused"}
    assert S.tasks.summary()["by_status"] == {}


def test_closed_gate_does_nothing(S):
    S.tasks.set_engine(True, "owner")
    S.mp.setattr(S.schedule.gate, "allowed", lambda: False)
    assert S.schedule.run(probes=PROBES)["why"] == "Echo Evolve is closed"
    assert S.tasks.summary()["by_status"] == {}


def test_routines_are_only_the_harmless_no_model_kinds(S):
    assert set(S.schedule.ROUTINES) == {"health_probe", "feedback_review", "procedure_snapshot", "reflect_review", "turn_checks"}
    for kind in S.schedule.ROUTINES:
        assert S.tasks.HANDLERS[kind].needs_model is False
    assert "reason" not in S.schedule.ROUTINES


def test_on_files_due_routines_once_and_runs_them(S):
    S.tasks.set_engine(True, "owner")
    r = S.schedule.run(probes=PROBES)
    assert r["ran"] and set(r["filed"]) == set(S.schedule.ROUTINES)
    r2 = S.schedule.run(probes=PROBES)                           # same moment: nothing is due again
    assert r2["ran"] and r2["filed"] == []
    kinds = [t["kind"] for t in S.tasks.list_(None, 50)]
    assert sorted(kinds) == sorted(set(kinds))                   # each kind filed once


def test_a_routine_comes_due_again_after_its_interval(S):
    S.tasks.set_engine(True, "owner")
    S.schedule.run(probes=PROBES)
    now = time.time()
    assert S.schedule.due(now + 60) == []
    assert S.schedule.due(now + 31 * 60) == ["health_probe"]
    assert set(S.schedule.due(now + 25 * 3600)) == set(S.schedule.ROUTINES)


def test_a_crash_inside_never_escapes(S):
    S.tasks.set_engine(True, "owner")
    S.mp.setattr(S.schedule.tasks, "tick", lambda **k: 1 / 0)
    r = S.schedule.run(probes=PROBES)
    assert r["ran"] is False and "ZeroDivisionError" in r["why"]


def test_active_needs_engine_on_and_agent_installed(S):
    from evolve import timer
    S.mp.setattr(timer, "installed", lambda: True)
    assert S.schedule.active() is False
    S.tasks.set_engine(True, "owner")
    assert S.schedule.active() is True
    S.mp.setattr(timer, "installed", lambda: False)
    assert S.schedule.active() is False


def test_routines_really_run_to_completion_over_a_few_passes(S):
    S.tasks.set_engine(True, "owner")
    for _ in range(8):
        S.schedule.run(probes=PROBES)
    done = {t["kind"] for t in S.tasks.list_("done", 50)}
    assert "health_probe" in done and len(S.tasks.list_("failed", 50)) == 0, S.tasks.summary()
