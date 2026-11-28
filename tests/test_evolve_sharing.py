"""Directive Stage 3 step 3.3: sharing rules. Throwaway test PIN in an isolated root (never the owner's real one). Synthetic memory database (same as the unified-view tests)."""
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_evolve_unified import DDL, M  # noqa: E402

PIN = "4821"


@pytest.fixture()
def S(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    (tmp_path / "data").mkdir()
    db = sqlite3.connect(tmp_path / "data" / "memory.sqlite")
    db.executescript(DDL)
    now = time.time()
    for i, k, c, st, src, tb, hid, ppl, span in M:
        db.execute("INSERT INTO memories VALUES (?,?,?,?,1,?,?,?,?,?,?,?)", (i, k, c, st, src, now - i, now, tb, hid, ppl, span))
    db.executemany("INSERT INTO turns (id, role, content, ts, speaker) VALUES (?,?,?,?,?)", [(1, "user", "x", 0, "loved_one"), (2, "user", "y", 0, "loved_one"), (3, "user", "a", 0, "owner"), (4, "user", "b", 0, "loved_one")])
    for i, (t, n) in enumerate([("person", "the owner"), ("person", "the loved one"), ("place", "Lake")], 1):
        db.execute("INSERT INTO entities VALUES (?,?,?,NULL,1,?,?,?,'s')", (i, t, n, now, now, now))
    db.execute("INSERT INTO facts (id,subject_id,predicate,object_id,value,status,confidence,source,span,memory_id,created) VALUES (2,2,'visited',3,NULL,'inferred',0.9,'memory','',3,?)", (now,))
    db.executemany("INSERT INTO episodes (id, kind, start, end, first_turn, last_turn, turns, speakers, created) VALUES (?,?,?,?,?,?,?,?,?)", [(3, "conversation", now, now, 5, 5, 1, "loved_one", now)])
    db.commit()
    db.close()
    from evolve import audit, gate, paths, pin, sharing, unified
    from evolve.orchestrator import tasks, workspace
    paths.ensure()
    pin.set_pin(PIN)
    monkeypatch.setattr(gate, "allowed", lambda: True)
    monkeypatch.setattr(sharing.gate, "allowed", lambda: True)
    monkeypatch.setattr(tasks.gate, "allowed", lambda: True)
    return type("S", (), dict(sh=sharing, u=unified, ws=workspace, pin=pin, audit=audit, tasks=tasks, paths=paths))


def seen(S, viewer):
    return {r["rid"] for r in S.u.view(viewer, limit=500)["records"]}


def test_nothing_is_shared_by_default(S):
    assert S.sh.active_rules() == [] and "memory:4" not in seen(S, "owner") and "memory:4" not in seen(S, None)


def test_a_request_is_pending_and_changes_nothing(S):
    r = S.sh.request("memory:4", "owner", "I know this poem", by="echo")
    assert r == {"ok": True, "id": 1, "status": "pending"} and S.sh.active_rules() == []
    assert "memory:4" not in seen(S, "owner")
    assert S.sh.list_("pending")[0]["requested_by"] == "echo" and S.sh.list_()[0]["reason"] == "I know this poem"


def test_requests_are_validated(S):
    bad = lambda *a: not S.sh.request(*a)["ok"]  # noqa: E731
    assert bad("memory:abc", "owner") and bad("4", "owner") and bad("memory:4", "everyone") and bad("lesson:1", "owner")
    assert S.sh.request("memory:999", "owner")["why"] == "no such item (or it was forgotten)"
    assert S.sh.request("memory:6", "owner")["why"].startswith("no such item")                 # forgotten (hidden) memory
    assert S.sh.request("memory:1", "owner")["why"] == "already visible to owner"
    assert S.sh.request("memory:5", "both")["why"] == "already visible to both"                # shared conversation


def test_loved_one_owned_items_can_never_be_shared_from_here(S):
    for item in ("memory:3", "fact:2", "episode:3"):                                           # school summary, a fact read from it, a the loved one-only conversation
        for to in ("owner", "both", "loved_one"):
            r = S.sh.request(item, to)
            assert not r["ok"] and "the loved one-only" in r["why"], (item, to)
    assert S.sh.list_() == []


def test_a_closed_gate_takes_no_requests(S, monkeypatch):
    monkeypatch.setattr(S.sh.gate, "allowed", lambda: False)
    assert not S.sh.request("memory:4", "owner")["ok"]


def test_duplicates_and_the_pending_cap(S, monkeypatch):
    a = S.sh.request("memory:4", "owner")
    b = S.sh.request("memory:4", "owner")
    assert b["duplicate"] and b["id"] == a["id"] and len(S.sh.list_()) == 1
    monkeypatch.setattr(S.sh, "MAX_PENDING", 1)
    assert "already waiting" in S.sh.request("memory:8", "owner")["why"]


def test_only_the_pin_approves_and_a_wrong_pin_changes_nothing(S):
    rid = S.sh.request("memory:4", "owner")["id"]
    r = S.sh.decide(rid, True, "0000")
    assert not r["ok"] and "pin refused" in r["why"] and S.sh.active_rules() == []
    assert S.sh.list_()[0]["status"] == "pending"
    r = S.sh.decide(rid, True, PIN)
    assert r["ok"] and r["results"][0]["status"] == "approved"
    assert S.sh.active_rules() == [{"scope": "memory", "id": "memory:4", "to": "owner"}]


def test_an_approved_rule_opens_exactly_that_item_for_exactly_that_person(S):
    S.sh.decide(S.sh.request("memory:4", "owner")["id"], True, PIN)
    assert "memory:4" in seen(S, "owner") and "memory:4" not in seen(S, "loved_one") and "memory:4" not in seen(S, None)
    assert "memory:8" not in seen(S, "owner")                                                    # the other unknown item stays closed
    assert S.u.text("memory:4", "owner")["text"] == "A poem" and not S.u.text("memory:4", "loved_one")["ok"]
    c = S.u.counts("owner")
    assert c["visible"] + c["withheld"] == c["total"]


def test_a_rule_for_both_reaches_both_and_internal_work(S):
    S.sh.decide(S.sh.request("memory:8", "both")["id"], True, PIN)
    assert all("memory:8" in seen(S, v) for v in ("owner", "loved_one", None))


def test_the_orchestrator_workspace_honours_approved_rules(S):
    S.tasks.register(S.tasks.Handler("k", lambda c: {"ok": True}, needs_model=False))
    tb = S.tasks.submit("k", "owner task", person="owner")["id"]
    before = S.ws.add(tb, "memory_ref", ref="4")
    assert not before["ok"] and "not for owner" in before["why"]
    S.sh.decide(S.sh.request("memory:4", "owner")["id"], True, PIN)
    after = S.ws.add(tb, "memory_ref", ref="4")
    assert after["ok"] and S.ws.entries(tb, "memory_ref")[0]["owner"] == "unknown"             # shared by rule, still recorded as what it is
    tl = S.tasks.submit("k", "loved_one task", person="loved_one")["id"]
    assert not S.ws.add(tl, "memory_ref", ref="4")["ok"]


def test_reject_has_no_effect_and_a_rule_cannot_be_decided_twice(S):
    rid = S.sh.request("memory:4", "owner")["id"]
    assert S.sh.decide(rid, False, PIN)["results"][0]["status"] == "rejected" and "memory:4" not in seen(S, "owner")
    again = S.sh.decide(rid, True, PIN)
    assert not again["ok"] and "already rejected" in again["results"][0]["why"]
    assert S.sh.request("memory:4", "owner")["id"] != rid                                      # a rejected request can be made afresh


def test_one_pin_entry_decides_several_rules_and_costs_one_attempt(S, monkeypatch):
    ids = [S.sh.request("memory:4", "owner")["id"], S.sh.request("memory:8", "owner")["id"]]
    calls = []
    real = S.pin.verify
    monkeypatch.setattr(S.sh.pin, "verify", lambda p: calls.append(p) or real(p))
    r = S.sh.decide(ids, True, PIN)
    assert r["ok"] and len(calls) == 1 and {x["status"] for x in r["results"]} == {"approved"}
    assert {"memory:4", "memory:8"} <= seen(S, "owner")
    assert not S.sh.decide([], True, PIN)["ok"]


def test_revoke_needs_the_pin_and_closes_the_door_again(S):
    rid = S.sh.request("memory:4", "owner")["id"]
    assert not S.sh.revoke(rid, PIN)["ok"]                                                     # only an approved rule can be revoked
    S.sh.decide(rid, True, PIN)
    assert not S.sh.revoke(rid, "0000")["ok"] and "memory:4" in seen(S, "owner")
    assert S.sh.revoke(rid, PIN) == {"ok": True, "id": rid, "status": "revoked"} and "memory:4" not in seen(S, "owner")


def test_the_pin_never_reaches_the_audit_log_or_the_database(S):
    rid = S.sh.request("memory:4", "owner")["id"]
    S.sh.decide(rid, True, PIN)
    S.sh.revoke(rid, PIN)
    log = __import__("re").sub(r'"(?:h|prev)": "[0-9a-f]{64}"', "", S.paths.AUDIT.read_text())
    assert PIN not in log and "sharing.requested" in log and "sharing.approved" in log and "sharing.revoked" in log and S.audit.verify()["ok"]
    assert PIN not in json.dumps(S.sh.list_())


def test_it_fails_closed(S, monkeypatch):
    S.sh.decide(S.sh.request("memory:4", "owner")["id"], True, PIN)
    assert "memory:4" in seen(S, "owner")
    monkeypatch.setattr(S.sh, "_conn", lambda: (_ for _ in ()).throw(RuntimeError("db broken")))
    assert S.sh.active_rules() == [] and "memory:4" not in seen(S, "owner")                     # trouble = nothing shared, and no exception


def test_candidates_list_ids_and_reasons_only(S):
    c = S.sh.candidates()
    assert c["memories"] >= 2 and c["sample"] and all(set(x) == {"rid", "reason", "retention"} for x in c["sample"])
    assert "A poem" not in json.dumps(c) and "weather" not in json.dumps(c)
    assert all(x["rid"].startswith("memory:") for x in c["sample"])


def test_never_touches_echos_memory():
    src = (Path(__file__).resolve().parents[1] / "evolve" / "sharing.py").read_text()
    for bad in ("sqlite3", "memory.sqlite", "forget(", "open_ro(", "write_text"):
        assert bad not in src, bad
