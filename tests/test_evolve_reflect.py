"""Directive Stage 3 step 3.4: reflective memory (Echo Evolve's own insights). Isolated EVOLVE_ROOT, throwaway test PIN, synthetic memory database; no model, no network."""
import inspect
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_evolve_unified import DDL  # noqa: E402

PIN = "4821"


@pytest.fixture()
def X(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    (tmp_path / "data").mkdir()
    db = sqlite3.connect(tmp_path / "data" / "memory.sqlite")
    db.executescript(DDL)
    db.execute("INSERT INTO memories VALUES (1,'memory','A plain note','confirmed',1,'owner:chat',1,1,'owner',NULL,'',NULL)")
    db.commit()
    db.close()
    from evolve import audit, gate, paths, pin, proposals, unified
    from evolve.orchestrator import feedback, reflect, tasks
    paths.ensure()
    pin.set_pin(PIN)
    for mod in (gate, reflect.gate, tasks.gate):
        monkeypatch.setattr(mod, "allowed", lambda: True)
    tasks.register(tasks.Handler("k", lambda c: {"ok": True}, needs_model=False))
    return type("X", (), dict(r=reflect, fb=feedback, tasks=tasks, u=unified, audit=audit, paths=paths, proposals=proposals, mem=tmp_path / "data" / "memory.sqlite"))


def finding(X, kind="failing_kind", subject="reason", severity="high", metric=None, status="open"):
    metric = {"n": 9, "fail_share": 0.6, "timed_out": 2} if metric is None else metric
    with X.fb._conn() as c:
        return c.execute("INSERT INTO orch_feedback (first_seen, last_seen, kind, subject, severity, metric, detail, status, fingerprint) VALUES (?,?,?,?,?,?,?,?,?)",
                         (1, 1, kind, subject, severity, json.dumps(metric), "d", status, f"{kind}:{subject}:{time.time_ns()}")).lastrowid


def task(X, person=None):
    return X.tasks.submit("k", f"t{time.time_ns()}", person=person)["id"]


def rlog(X, pathway="system1", needs_review=0, n=1):
    with X.r._conn() as c:
        for _ in range(n):
            c.execute("INSERT INTO orch_reason_log (t, qhash, pathway, providers, calls, ms, confidence, claim_class, triggers, verdict, independent, needs_review, cache_hit, degraded) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (time.time() - 60, f"h{time.time_ns()}", pathway, "local", 1, 1000, 0.8, "inferred", "[]", None, 1, needs_review, 0, "[]"))


def add(X, text="Reason tasks fail in most runs.", ev=None, **kw):
    kw.setdefault("kind", "process")
    kw.setdefault("subject", "task:reason")
    return X.r.add(text=text, evidence=ev if ev is not None else [{"kind": "finding", "id": finding(X)}], **kw)


# ---------- evidence is mandatory and must be real ----------
def test_no_evidence_no_insight(X):
    for ev in (None, [], "x", [{"kind": "finding"}], [{"kind": "gossip", "id": 1}]):
        assert not X.r.add("process", "task:x", "Something.", ev)["ok"]


def test_cited_evidence_must_exist(X):
    for ev in ([{"kind": "finding", "id": 999}], [{"kind": "task", "id": 999}], [{"kind": "reasoning", "id": 999}], [{"kind": "proposal", "id": 999}], [{"kind": "finding", "id": "1"}]):
        r = X.r.add("process", "task:x", "Something.", ev)
        assert not r["ok"] and ("does not exist" in r["why"]), ev
    tid = task(X)
    assert X.r.add("process", "task:x", "Something is slow.", [{"kind": "task", "id": tid}])["ok"]


def test_a_window_needs_enough_samples(X):
    bad = X.r.add("reasoning", "system1", "Fast path is fine.", [{"kind": "window", "n": 4, "days": 7}])
    assert not bad["ok"] and "n >= 5" in bad["why"]
    assert X.r.add("reasoning", "system1", "Fast path is fine.", [{"kind": "window", "n": 5, "days": 7, "what": "answers"}])["ok"]


def test_every_kind_of_evidence_can_be_cited(X):
    pid = X.proposals.add({"title": "A proposal", "problem": "p", "solution": "s", "risk_class": "low"})
    rlog(X)
    with X.r._conn() as c:
        rid = c.execute("SELECT MAX(id) FROM orch_reason_log").fetchone()[0]
    ev = [{"kind": "finding", "id": finding(X)}, {"kind": "task", "id": task(X)}, {"kind": "reasoning", "id": rid}, {"kind": "proposal", "id": pid}]
    r = X.r.add("process", "task:mix", "Several signals agree.", ev)
    assert r["ok"] and len(X.r.get(r["id"])["evidence"]) == 4


# ---------- the class is computed, never chosen ----------
def test_class_and_confidence_are_computed_and_capped(X):
    assert "claim_class" not in inspect.signature(X.r.add).parameters                      # a caller cannot even ask for one
    one_task = X.r.add("process", "task:a", "One run looked slow.", [{"kind": "task", "id": task(X)}], confidence=1.0)
    assert one_task["claim_class"] == "speculative" and X.r.get(one_task["id"])["confidence"] <= 0.5
    from_finding = add(X, "Reason tasks fail often.", confidence=1.0)
    row = X.r.get(from_finding["id"])
    assert row["claim_class"] == "inferred" and row["confidence"] <= 0.8
    two = X.r.add("process", "task:b", "Two runs looked slow.", [{"kind": "task", "id": task(X)}, {"kind": "task", "id": task(X)}])
    assert two["claim_class"] == "inferred"
    for i in X.r.list_():
        assert i["claim_class"] in ("inferred", "speculative") and i["confidence"] <= 0.8


def test_new_insights_are_candidates_and_change_nothing(X):
    before = X.tasks.summary()
    r = add(X)
    assert r["status"] == "candidate" and X.r.get(r["id"])["reviewed"] is None
    assert X.tasks.summary()["by_status"] == before["by_status"]


# ---------- privacy ----------
@pytest.mark.parametrize("text", ["Notes about the loved one's students and IEP goals", "Call 555-555-0100 about it", "Email owner@example.com the result", "See /Users/someone/file.txt for details",
                                  "The pin 123456 was used", "key sk-abcdefghijklmnopqrstuvwxyz123456 leaked"])
def test_private_text_is_never_recorded(X, text):
    r = add(X, text)
    assert not r["ok"] and X.r.list_() == []


def test_shape_limits(X):
    assert not add(X, "x" * 301)["ok"] and not add(X, "")["ok"] and not add(X, kind="gossip")["ok"] and not add(X, polarity=2)["ok"] and not add(X, subject="")["ok"]


def test_a_closed_gate_takes_no_insights(X, monkeypatch):
    monkeypatch.setattr(X.r.gate, "allowed", lambda: False)
    assert not add(X)["ok"]


# ---------- duplicates, rejection ----------
def test_the_same_insight_merges_its_evidence_and_counts_support(X):
    f1, f2 = finding(X), finding(X)
    a = X.r.add("process", "task:reason", "Reason tasks fail in most runs.", [{"kind": "finding", "id": f1}])
    b = X.r.add("process", "task:reason", "Reason tasks fail in most runs.", [{"kind": "finding", "id": f2}])
    assert b["duplicate"] and b["id"] == a["id"]
    row = X.r.get(a["id"])
    assert row["supports"] == 2 and {e["id"] for e in row["evidence"]} == {f1, f2} and len(X.r.list_()) == 1


def test_a_rejected_insight_is_never_proposed_again(X):
    a = add(X)
    assert X.r.review(a["id"], False, PIN)["status"] == "rejected"
    again = add(X)
    assert not again["ok"] and "rejected" in again["why"]


# ---------- ownership follows the cited tasks ----------
def test_owner_follows_the_cited_tasks(X):
    mk = lambda persons: X.r.add("process", f"task:{persons}", "Runs looked slow.", [{"kind": "task", "id": task(X, p)} for p in persons])["id"]    # noqa: E731
    assert X.r.add("process", "task:none", "Runs looked slow.", [{"kind": "finding", "id": finding(X)}])["owner"] == "echo"
    assert X.r.get(mk(["owner"]))["owner"] == "owner" and X.r.get(mk(["loved_one"]))["owner"] == "loved_one"
    assert X.r.get(mk(["owner", "loved_one"]))["owner"] == "unknown"


def seen(X, viewer):
    return {r["rid"] for r in X.u.view(viewer, limit=500, db_path=X.mem, kinds=("reflective",))["records"]}


def test_unified_view_lists_insights_by_owner_and_retention(X):
    echo = X.r.add("process", "task:e", "Echo level note.", [{"kind": "finding", "id": finding(X)}])["id"]
    b = X.r.add("process", "task:b", "the owner task note.", [{"kind": "task", "id": task(X, "owner")}, {"kind": "task", "id": task(X, "owner")}])["id"]
    lo = X.r.add("process", "task:l", "the loved one task note.", [{"kind": "task", "id": task(X, "loved_one")}, {"kind": "task", "id": task(X, "loved_one")}])["id"]
    mixed = X.r.add("process", "task:m", "Mixed task note.", [{"kind": "task", "id": task(X, "owner")}, {"kind": "task", "id": task(X, "loved_one")}])["id"]
    assert seen(X, "owner") == {f"reflect:{echo}", f"reflect:{b}"} and seen(X, "loved_one") == {f"reflect:{echo}", f"reflect:{lo}"}
    assert seen(X, None) == {f"reflect:{echo}"} and f"reflect:{mixed}" not in seen(X, "owner") | seen(X, "loved_one") | seen(X, None)
    recs = {r["rid"]: r for r in X.u.view("owner", limit=500, db_path=X.mem, kinds=("reflective",))["records"]}
    assert recs[f"reflect:{echo}"]["retention"] == "short_lived" and recs[f"reflect:{echo}"]["kind"] == "reflective" and recs[f"reflect:{echo}"]["claim_class"] in ("inferred", "speculative")
    X.r.review(echo, True, PIN)
    assert {r["rid"]: r for r in X.u.view("owner", limit=500, db_path=X.mem, kinds=("reflective",))["records"]}[f"reflect:{echo}"]["retention"] == "reviewable"
    assert X.u.text(f"reflect:{echo}", "owner", db_path=X.mem)["text"] == "Echo level note." and not X.u.text(f"reflect:{lo}", "owner", db_path=X.mem)["ok"]
    assert X.u.counts("owner", db_path=X.mem)["by_kind"]["reflective"] == 4


def test_only_active_insights_are_listed(X):
    a, b = add(X, "First note.")["id"], add(X, "Second note.", subject="task:other")["id"]
    X.r.review(b, False, PIN)
    assert seen(X, "owner") == {f"reflect:{a}"}


# ---------- generating candidates from the feedback loop ----------
def test_candidates_come_from_findings_with_their_numbers_and_no_text(X):
    f = finding(X, "failing_kind", "reason", metric={"n": 9, "fail_share": 0.6, "timed_out": 2})
    finding(X, "deliberation_unresolved", "system2", "medium", {"system2": 8, "s2_needs_review_share": 0.5})
    finding(X, "stuck_question", "abcdef123456", "medium", {"asked": 3, "unresolved": 3})
    r = X.r.from_feedback()
    assert len(r["created"]) == 3 and r["refused"] == []
    rows = {i["subject"]: i for i in X.r.list_()}
    assert "60%" in rows["task:reason"]["text"] and "9 runs" in rows["task:reason"]["text"] and rows["task:reason"]["evidence"] == [{"kind": "finding", "id": f}]
    assert rows["question:abcdef123456"]["kind"] == "knowledge" and all(i["polarity"] == -1 for i in rows.values())
    again = X.r.from_feedback()
    assert again["created"] == [] and again["already_known"] == 3                                 # nothing duplicated


def test_healthy_statistics_give_positive_insights_only_with_enough_data(X):
    rlog(X, "system1", n=9)
    rlog(X, "system2", needs_review=0, n=1)
    assert X.r.from_feedback()["created"] != []                                                  # 10 answers, 10% escalated
    pos = [i for i in X.r.list_() if i["polarity"] == 1]
    assert pos and pos[0]["subject"] == "system1" and pos[0]["evidence"][0]["kind"] == "window" and pos[0]["evidence"][0]["n"] == 10


def test_no_data_no_insights(X):
    rlog(X, "system1", n=3)
    assert X.r.from_feedback()["created"] == []


# ---------- consolidation ----------
def test_near_duplicates_are_merged_with_their_evidence(X):
    f1, f2 = finding(X), finding(X)
    a = X.r.add("process", "task:reason", "Reason tasks fail often in many runs.", [{"kind": "finding", "id": f1}])["id"]
    b = X.r.add("process", "task:reason", "Reason tasks fail often in many runs today.", [{"kind": "finding", "id": f2}])["id"]
    assert a != b
    r = X.r.consolidate()
    assert r["merged"] == 1 and X.r.get(b)["status"] == "merged" and X.r.get(b)["merged_into"] == a
    keep = X.r.get(a)
    assert keep["supports"] == 2 and {e["id"] for e in keep["evidence"]} == {f1, f2}


def test_dissimilar_insights_are_not_merged(X):
    add(X, "Reason tasks fail often in many runs.")
    add(X, "Memory pressure paused every background job overnight.", subject="task:reason")
    assert X.r.consolidate()["merged"] == 0


def test_opposite_claims_about_one_subject_are_flagged_never_resolved(X):
    neg = add(X, "Deliberate reasoning often needs review.", kind="reasoning", subject="system2", polarity=-1)["id"]
    pos = add(X, "Deliberate reasoning resolved most answers.", kind="reasoning", subject="system2", polarity=1)["id"]
    r = X.r.consolidate()
    assert r["contradictions"] == 1 and X.r.get(neg)["contradicts"] == [pos] and X.r.get(pos)["contradicts"] == [neg]
    assert X.r.get(neg)["status"] == "candidate" and X.r.get(pos)["status"] == "candidate" and X.r.stats()["contradictions"] == 2     # both kept; nobody silently wins
    X.r.review(neg, False, PIN)
    X.r.consolidate()
    assert X.r.get(pos)["contradicts"] == []                                                      # once one is rejected the flag clears
    other = add(X, "A different subject entirely.", kind="reasoning", subject="system1", polarity=1)["id"]
    X.r.consolidate()
    assert X.r.get(other)["contradicts"] == []


def test_unreviewed_candidates_expire_but_kept_insights_do_not(X):
    old = add(X, "Old candidate note.")["id"]
    kept = add(X, "Old kept note.", subject="task:kept")["id"]
    X.r.review(kept, True, PIN)
    with X.r._conn() as c:
        c.execute("UPDATE orch_reflect SET created=? WHERE id IN (?,?)", (time.time() - 40 * 86400, old, kept))
    r = X.r.consolidate()
    assert r["expired"] == 1 and X.r.get(old)["status"] == "expired" and X.r.get(kept)["status"] == "kept"


def test_an_insight_goes_stale_when_its_findings_no_longer_hold(X):
    f = finding(X)
    kept = X.r.add("process", "task:a", "Reason tasks fail often.", [{"kind": "finding", "id": f}])["id"]
    cand = X.r.add("process", "task:b", "Other tasks fail often.", [{"kind": "finding", "id": f}])["id"]
    held = X.r.add("process", "task:c", "A task looked slow once.", [{"kind": "task", "id": task(X)}])["id"]
    X.r.review(kept, True, PIN)
    with X.fb._conn() as c:
        c.execute("UPDATE orch_feedback SET status='cleared' WHERE id=?", (f,))
    r = X.r.consolidate()
    assert X.r.get(kept)["status"] == "stale" and X.r.get(cand)["status"] == "expired" and X.r.get(held)["status"] == "candidate"
    assert r["stale"] == 1 and r["expired"] == 1
    assert X.r.review(kept, True, PIN)["status"] == "kept"                                        # the owner can re-keep a stale one


# ---------- review needs the PIN and changes nothing else ----------
def test_only_the_pin_keeps_an_insight_and_keeping_does_not_raise_its_class(X):
    a = add(X)["id"]
    before = X.r.get(a)
    assert not X.r.review(a, True, "0000")["ok"] and X.r.get(a)["status"] == "candidate"
    assert X.r.review(a, True, PIN) == {"ok": True, "id": a, "status": "kept"}
    after = X.r.get(a)
    assert (after["claim_class"], after["confidence"]) == (before["claim_class"], before["confidence"]) and after["reviewed_by"] == "owner"
    again = X.r.review(a, False, PIN)
    assert not again["ok"] and "already kept" in again["why"] and not X.r.review(999, True, PIN)["ok"]


def test_the_pin_never_reaches_the_log(X):
    a = add(X)["id"]
    X.r.review(a, True, PIN)
    log = __import__("re").sub(r'"(?:h|prev)": "[0-9a-f]{64}"', "", X.paths.AUDIT.read_text())
    assert PIN not in log and "reflect.proposed" in log and "reflect.kept" in log and X.audit.verify()["ok"] and PIN not in json.dumps(X.r.list_())


# ---------- it cannot reach Echo's memory ----------
def test_there_is_no_way_into_echos_memory(X):
    full = (Path(__file__).resolve().parents[1] / "evolve" / "orchestrator" / "reflect.py").read_text()
    src = full.split('"""', 2)[2]                                   # the code, not the explanatory docstring (which names memory.sqlite to say it is never touched)
    assert "memory.sqlite" in full and src.strip().startswith("from __future__")
    for bad in ("sqlite3", "memory.sqlite", "open_ro(", "forget(", "def promote", "memory_adder", "write_text"):
        assert bad not in src, bad
    before = X.mem.stat().st_mtime_ns
    add(X)
    X.r.consolidate()
    X.u.counts("owner", db_path=X.mem)
    assert X.mem.stat().st_mtime_ns == before


# ---------- engine ----------
def test_the_engine_can_run_the_review_task(X, monkeypatch):
    from evolve.orchestrator import resources
    monkeypatch.setattr(resources.gate, "allowed", lambda: True)
    monkeypatch.setattr(resources.config, "load", lambda: {"tower": {"use": False}})
    X.tasks.set_engine(True)
    finding(X)
    pr = {"mac": lambda: {"reachable": True, "free_percent": 60, "total_gb": 16},
          "scheduler": lambda: {"reachable": True, "background": "allowed", "reason": None, "running": [], "memory_free_percent": 60, "min_free_percent": 10},
          "ollama": lambda: {"reachable": True, "resident": [], "resident_gb": 0.0}, "tower": lambda: {"online": False, "reason": "", "trusted_gpu": None}}
    tid = X.tasks.submit("reflect_review", "reflect")["id"]
    X.tasks.tick(probes=pr, yield_probe=lambda: None)
    t = X.tasks.get(tid)
    assert t["status"] == "done" and t["result"]["created"] == 1 and len(X.r.list_("candidate")) == 1
