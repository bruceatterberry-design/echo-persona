"""Metacognitive monitor, turn checks (Phase 7): topic transitions, unknowns, retrieval misses, correction signals, on synthetic turn traces. Counts only, no words."""
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def tc(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import paths
    paths.ensure()
    from evolve.orchestrator import turn_checks
    return turn_checks


def rec(thread, intent="question", kind="chat", mem=(), label=None, hints=(), ambiguous=0, speaker="owner", started=0.0):
    return {"started": started, "speaker": speaker, "hints": list(hints), "memory_ids": list(mem), "plan": {"kind": kind},
            "grounding": {"label": label} if label else {}, "dialogue": {"thread": thread, "intents": [{"type": intent}], "ambiguous": ambiguous}}


def test_topic_transitions_and_returns(tc):
    r = [rec("a"), rec("a"), rec("b"), rec("b"), rec("a"), rec("c")]           # a->b (new), b->a (a return, a was seen 2 turns ago), a->c (new)
    m = tc.measure(r)
    assert m["topic"] == {"threads": 3, "transitions": 3, "returns": 1, "transitions_per_100": 50.0} and m["turns"] == 6 and m["enough"] is False
    far = [rec("a")] + [rec("b")] * 14 + [rec("a")]                              # a was last seen more than 12 turns ago: not counted as a return
    assert tc.measure(far)["topic"]["returns"] == 0 and tc.measure(far)["topic"]["transitions"] == 2


def test_retrieval_knowledge_and_reasoning_signals(tc):
    r = [rec("a", kind="memory", mem=[1, 2]), rec("a", kind="memory", mem=[], label="unknown"), rec("a", kind="memory", mem=[]), rec("a", kind="chat"),
         rec("a", intent="correction", hints=["premise_note"]), rec("a", hints=["honesty_note", "premise_note"], ambiguous=2)]
    m = tc.measure(r)
    assert m["retrieval"] == {"memory_questions": 3, "no_memory_found": 2, "rate": round(2 / 3, 3)}
    assert m["knowledge"]["asked_and_unknown"] == 1
    assert m["reasoning"]["corrected_by_person"] == 1 and m["reasoning"]["checks_fired"] == {"premise_note": 2, "honesty_note": 1}
    assert m["ambiguity"]["unresolved_references"] == 2


def test_loved_one_is_left_out_and_empty_input_is_safe(tc):
    assert tc.measure([rec("a", speaker="loved_one", kind="memory")] * 5)["turns"] == 0
    m = tc.measure([])
    assert m["turns"] == 0 and m["topic"]["transitions_per_100"] is None and m["retrieval"]["rate"] is None


def test_report_reads_the_trace_database_and_compares_two_windows(tc, tmp_path):
    now = 1_800_000_000.0
    (tmp_path / "data").mkdir(exist_ok=True)
    db = sqlite3.connect(tmp_path / "data" / "workspace.sqlite")
    db.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, started REAL, record TEXT)")
    for i in range(5):
        db.execute("INSERT INTO turns (started, record) VALUES (?,?)", (now - 3 * 86400 + i, json.dumps(rec(f"t{i}", started=now - 3 * 86400 + i))))
    for i in range(3):
        db.execute("INSERT INTO turns (started, record) VALUES (?,?)", (now - 20 * 86400 + i, json.dumps(rec("old", started=now - 20 * 86400 + i))))
    db.commit(); db.close()
    r = tc.report(tmp_path, now)
    assert r["ok"] and r["latest_14_days"]["turns"] == 5 and r["latest_14_days"]["topic"]["transitions"] == 4 and r["previous_14_days"]["turns"] == 3
    assert tc.report(tmp_path / "nowhere", now)["ok"] is False                      # a missing database says so instead of raising


def test_snapshot_keeps_a_counts_only_daily_file_and_the_routine_is_registered(tc, tmp_path):
    from evolve import paths
    from evolve.orchestrator import schedule, tasks
    now = time.time()
    (tmp_path / "data").mkdir(exist_ok=True)
    db = sqlite3.connect(tmp_path / "data" / "workspace.sqlite")
    db.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, started REAL, record TEXT)")
    db.execute("INSERT INTO turns (started, record) VALUES (?,?)", (now - 100, json.dumps(rec("a", started=now - 100))))
    db.commit(); db.close()
    s = tc.snapshot(tmp_path, now)
    f = paths.DATA / "metacog" / s["file"]
    assert s["ok"] and json.loads(f.read_text())["turns"] == 1
    assert "turn_checks" in schedule.ROUTINES
    assert "turn_checks" in tasks.HANDLERS and tasks.HANDLERS["turn_checks"].needs_model is False
