"""Memory layer dashboard data + the screen's PIN decisions (reflect / share). Isolated EVOLVE_ROOT, throwaway PIN, synthetic memory database."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_evolve_reflect import PIN, X, add  # noqa: F401,E402


def snap(X):
    from evolve import memview
    return memview.snapshot()


def test_snapshot_shape_json_and_no_memory_text(X):
    d = snap(X)
    s = json.dumps(d)
    assert {"layers", "ownership", "retention", "redundancy", "sharing", "entities", "reflective", "procedural"} <= set(d)
    assert "A plain note" not in s and d["layers"]["total"] >= 1 and d["retention"]["applies"] is False


def test_a_failing_part_becomes_an_error_note_not_a_crash(X, monkeypatch):
    from evolve import ownership
    monkeypatch.setattr(ownership, "report", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    d = snap(X)
    assert d["ownership"] == {"error": "RuntimeError"} and "layers" in d


def test_reflective_text_shown_for_echo_but_never_for_loved_one(X):
    mine, loved_one = add(X)["id"], add(X, "Another Reason insight about tasks.", ev=[{"kind": "finding", "id": 1}], subject="task:other")["id"]
    with X.r._conn() as c:
        c.execute("UPDATE orch_reflect SET owner='loved_one' WHERE id=?", (loved_one,))
    d = snap(X)["reflective"]
    assert [p["id"] for p in d["pending"]] == [mine] and d["pending_hidden"] == 1 and "Another" not in json.dumps(d)


def test_decide_reflect_needs_the_pin_and_keeps(X):
    from evolve import decide
    i = add(X)["id"]
    assert not decide.run("reflect", i, "keep", "0000")["ok"] and X.r.get(i)["status"] == "candidate"
    assert decide.run("reflect", i, "keep", PIN)["ok"] and X.r.get(i)["status"] == "kept"
    j = add(X, "A second candidate insight.", subject="task:z")["id"]
    assert decide.run("reflect", j, "reject", PIN)["ok"] and X.r.get(j)["status"] == "rejected"


def test_decide_share_approve_reject_revoke(X):
    from evolve import decide, sharing
    a = sharing.request("memory:1", "loved_one", "needed", by="echo")
    assert a["ok"], a
    assert not decide.run("share", a["id"], "approve", "0000")["ok"]
    assert decide.run("share", a["id"], "approve", PIN)["ok"] and sharing.list_("approved")
    assert decide.run("share", a["id"], "revoke", PIN)["ok"] and not sharing.list_("approved")


def test_unknown_kinds_and_actions_refused(X):
    from evolve import decide
    assert not decide.run("reflect", 1, "delete", PIN)["ok"] and not decide.run("share", 1, "keep", PIN)["ok"] and not decide.run("promotion", 1, "delete", PIN)["ok"]


def test_wrong_pins_lock_the_new_kinds_too(X):
    from evolve import decide
    i = add(X)["id"]
    for _ in range(8):
        decide.run("reflect", i, "keep", "1111")
    r = decide.run("reflect", i, "keep", PIN)
    assert not r["ok"] and "locked" in r["why"] and X.r.get(i)["status"] == "candidate"


def test_every_figure_is_a_plain_number_or_string_never_a_nested_object(X):
    d = snap(X)

    def flat_ok(v):
        return v is None or isinstance(v, (int, float, str, bool))
    for blk, keys in (("redundancy", ("memories_listed", "withheld", "never_retrieved", "near_duplicates")), ("procedural", ("turns", "conversation", "tasks", "rules", "trends", "not_enough_runs"))):
        for k in keys:
            assert flat_ok(d[blk][k]), (blk, k, d[blk][k])


def test_entity_candidates_carry_no_names(X, monkeypatch):
    from evolve import resolution
    cand = {"a": {"id": 1, "name": "Zed Zed"}, "b": {"id": 2, "name": "Zed"}, "likelihood": 0.55, "reason": "first_name", "proposable": False, "title": "Zed Zed / Zed"}
    monkeypatch.setattr(resolution, "find", lambda viewer: {"entities": 2, "visible_entities": 2, "withheld_entities": 0, "candidates": [cand]})
    s = json.dumps(snap(X)["entities"])
    assert "Zed" not in s and "Possible match #1" in s
