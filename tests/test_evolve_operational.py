"""The evidence ledger (evolve/operational.py). Isolated EVOLVE_ROOT, fake criteria, throwaway PIN. No model, no network."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
PIN = "4821"


@pytest.fixture()
def O(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, decide, modules, operational, paths, pin
    paths.ensure()
    pin.set_pin(PIN)
    state = {"a": True, "b": True}
    crit = {"foundation": [{"id": "a", "text": "A", "fn": lambda: (state["a"], "a=" + str(state["a"])), "who": "auto"},
                           {"id": "b", "text": "B", "fn": lambda: (state["b"], "b"), "who": "auto"}],
            "security": [{"id": "boom", "text": "X", "fn": lambda: 1 / 0, "who": "auto"}]}
    monkeypatch.setattr(operational, "_criteria", lambda: crit)
    operational._cache["v"] = None
    return type("O", (), dict(op=operational, decide=decide, modules=modules, state=state, audit=audit, mp=monkeypatch))


def status(O, mid="foundation"):
    O.op._cache["v"] = None
    return {m["id"]: m["status"] for m in O.modules.inventory()}[mid]


def test_nothing_is_operational_just_because_the_checks_pass(O):
    assert O.op.evaluate("foundation")["ready"] is True
    assert status(O) == "foundation"                                          # ready but never declared


def test_declare_needs_every_check_and_the_pin(O):
    O.state["b"] = False
    r = O.op.declare("foundation", PIN)
    assert r["ok"] is False and "b" in r["why"]
    O.state["b"] = True
    assert O.op.declare("foundation", "0000")["ok"] is False and status(O) == "foundation"
    assert O.op.declare("foundation", PIN) == {"ok": True, "status": "operational"}
    assert status(O) == "operational"


def test_the_label_reverts_by_itself_when_a_check_starts_failing_and_returns(O):
    O.op.declare("foundation", PIN)
    O.state["a"] = False
    assert status(O) == "foundation"
    note = [m for m in O.modules.inventory() if m["id"] == "foundation"][0]["note"]
    assert "a" in note and "fail" in note
    O.state["a"] = True
    assert status(O) == "operational"


def test_a_check_that_crashes_counts_as_failing_not_as_an_error(O):
    ev = O.op.evaluate("security")
    assert ev["ready"] is False and ev["criteria"][0]["evidence"].startswith("check failed: ZeroDivisionError")


def test_module_without_written_criteria_cannot_be_declared(O):
    r = O.op.declare("graph", PIN)
    assert r["ok"] is False and "defined" in r["why"]


def test_withdraw_needs_the_pin(O):
    O.op.declare("foundation", PIN)
    assert O.op.withdraw("foundation", "0000")["ok"] is False and status(O) == "operational"
    assert O.op.withdraw("foundation", PIN)["ok"] is True and status(O) == "foundation"


def test_attest_only_known_keys_and_only_with_the_pin(O):
    O.mp.undo()                                                                 # use the real criteria for this one
    assert O.op.attest("security", "made_up", "", PIN)["ok"] is False
    assert O.op.attest("security", "tamper_drill", "", "0000")["ok"] is False
    assert O.op.attest("security", "tamper_drill", "done", PIN)["ok"] is True
    from evolve import operational
    ok, ev = operational._attested("security", "tamper_drill")()
    assert ok and "recorded by the owner" in ev


def test_verify_records_a_run_and_the_test_check_uses_it(O, tmp_path):
    O.mp.undo()
    from evolve import operational, paths
    (paths.ROOT / "tests").mkdir(exist_ok=True)
    for f in operational.TESTS["dream"]:
        (paths.ROOT / "tests" / (f + ".py")).write_text("")
    assert operational._tests("dream")()[0] is False                           # nothing recorded yet
    r = operational.verify("dream", runner=lambda p: (5, 0))
    assert r["ok"] and r["passed"] == 5 and operational._tests("dream")()[0] is True
    operational.verify("dream", runner=lambda p: (5, 1))
    assert operational._tests("dream")()[0] is False                           # the latest run has a failure


def test_an_old_run_or_a_changed_file_list_does_not_count(O):
    O.mp.undo()
    from evolve import operational
    with operational._conn() as c:
        import json
        c.execute("INSERT INTO ops_runs (t, module, files, passed, failed) VALUES (?,?,?,?,?)", (time.time() - 15 * 86400, "dream", json.dumps(sorted(operational.TESTS["dream"])), 9, 0))
    ok, ev = operational._tests("dream")()
    assert not ok and "days old" in ev
    with operational._conn() as c:
        c.execute("INSERT INTO ops_runs (t, module, files, passed, failed) VALUES (?,?,?,?,?)", (time.time(), "dream", json.dumps(["other"]), 9, 0))
    assert "changed" in operational._tests("dream")()[1]


def test_screens_decision_entry_point(O):
    assert O.decide.run("operational", 1, "declare", "0000")["ok"] is False
    assert O.decide.run("operational", 1, "declare", PIN)["ok"] is True        # module 1 = foundation (fake criteria all pass)
    assert status(O) == "operational"
    assert O.decide.run("operational", 99, "declare", PIN)["why"] == "bad item"
    assert O.decide.run("operational", 1, "bogus", PIN)["why"] == "not an allowed decision"
    assert O.decide.run("operational", 1, "withdraw", PIN)["ok"] is True and status(O) == "foundation"


def test_audit_records_declarations_without_the_pin(O):
    import json
    from evolve import paths
    O.op.declare("foundation", PIN)
    O.op.declare("foundation", "0000")
    rows = [json.loads(x) for x in (paths.DATA / "audit.jsonl").read_text().splitlines()]
    ops = [r for r in rows if r["event"].startswith("ops.")]
    assert [r["event"] for r in ops] == ["ops.declared", "ops.declare_refused"]       # the wrong PIN is logged as a refusal, not as a second declaration
    assert PIN not in json.dumps([{k: r[k] for k in ("actor", "detail", "event")} for r in rows])


def test_retract_voids_exactly_the_attestation_and_a_later_one_counts_again(O):
    O.mp.undo()
    from evolve import operational as op
    assert op.attest("security", "tamper_drill", "", PIN)["ok"] and op.attested("security", "tamper_drill")
    assert op.retract("security", "tamper_drill", "0000")["ok"] is False and op.attested("security", "tamper_drill")      # wrong PIN changes nothing
    assert op.retract("security", "tamper_drill", PIN)["ok"] is True and not op.attested("security", "tamper_drill")
    ok, ev = op._attested("security", "tamper_drill")()
    assert not ok and "taken back" in ev
    assert op.retract("security", "tamper_drill", PIN)["ok"] is False                                                     # nothing left to take back
    assert op.attest("security", "tamper_drill", "", PIN)["ok"] and op.attested("security", "tamper_drill")                # doing it for real later counts
    with op._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM ops_attest").fetchone()[0] == 2 and c.execute("SELECT COUNT(*) FROM ops_retract").fetchone()[0] == 1   # nothing deleted


def test_retract_rejects_unknown_keys_and_goes_through_the_screens_entry_point(O):
    O.mp.undo()
    from evolve import operational as op
    assert op.retract("security", "made_up", PIN)["ok"] is False
    keys = op.attest_keys()
    i = keys.index(("security", "tamper_drill")) + 1
    assert O.decide.run("attestation", i, "record", PIN)["ok"] is True
    assert O.decide.run("attestation", i, "retract", "0000")["ok"] is False and op.attested("security", "tamper_drill")
    assert O.decide.run("attestation", i, "retract", PIN)["ok"] is True and not op.attested("security", "tamper_drill")


def test_a_declared_module_falls_back_when_its_attestation_is_taken_back(O):
    O.mp.undo()
    from evolve import operational as op
    with op._conn() as c:
        pass
    op.attest("dream", "dream_roundtrip_reviewed", "", PIN)
    real = op._criteria
    O.mp.setattr(op, "_criteria", lambda: {"dream": [{"id": "reviewed", "text": "R", "fn": op._attested("dream", "dream_roundtrip_reviewed"), "who": "owner"}]})
    assert op.declare("dream", PIN)["ok"] and status(O, "dream") == "operational"
    op.retract("dream", "dream_roundtrip_reviewed", PIN)
    assert status(O, "dream") == "foundation"


def test_an_attestation_that_cannot_be_true_yet_is_refused_before_the_pin_is_even_checked(O):
    O.mp.undo()
    from evolve import operational as op
    assert "Peer is not connected" in op.blocked("social", "peer_first_exchange")
    r = op.attest("social", "peer_first_exchange", "", PIN)
    assert r["ok"] is False and "not possible yet" in r["why"].lower() and not op.attested("social", "peer_first_exchange")
    assert O.decide.run("attestation", op.attest_keys().index(("social", "peer_first_exchange")) + 1, "record", PIN)["ok"] is False
    assert op.blocked("security", "tamper_drill") is None and op.attest("security", "tamper_drill", "", PIN)["ok"]


def test_the_block_lifts_when_a_carrier_is_connected(O):
    O.mp.undo()
    from evolve import operational as op, peer
    O.mp.setattr(peer, "default_carrier", lambda: object())
    assert op.blocked("social", "peer_first_exchange") is None
    assert op.attest("social", "peer_first_exchange", "", PIN)["ok"] is True


def test_phase7_modules_have_written_criteria_and_old_positions_did_not_move():
    """The five modules that had no criteria now have them, appended AFTER the original seven (the screens refer to modules by 1-based position)."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import operational as op
    assert op.MODULE_IDS[:7] == ["foundation", "security", "orchestrator", "models", "curiosity", "dream", "social"]
    assert op.MODULE_IDS[7:] == ["memory", "graph", "metacog", "dialogue", "optimizer"]
    crit = op._criteria()
    for m in op.MODULE_IDS:
        ids = [c["id"] for c in crit[m]]
        assert "tests" in ids and "guarded" in ids, m                     # every module needs a recorded test run and intact guarded files
    for m in ("memory", "graph", "metacog", "dialogue", "optimizer"):
        assert len(crit[m]) >= 4 and all(c["who"] == "auto" for c in crit[m]), m          # checkable from evidence; the owner's PIN still declares


def test_readiness_checks_stay_fast_enough_for_a_screen_that_refreshes_every_three_seconds(monkeypatch):
    """The Evolve readiness screen polls every 3 s. A slow check (the Memory one once ran the full 5 s memory-layer snapshot) made the whole status call time out and flashed 'not available'."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import memview, operational as op

    def slow(*a, **k):
        raise AssertionError("the readiness check must not run the full memory-layer snapshot")
    monkeypatch.setattr(memview, "snapshot", slow)
    ok, ev = op._memory_view_works()                                   # uses the quick counts; on an empty test database it simply reports what it finds
    assert isinstance(ok, bool) and "memory-layer view reads" in ev
