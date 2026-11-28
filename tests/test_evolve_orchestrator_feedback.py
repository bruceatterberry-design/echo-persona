"""Orchestrator step 2.5: feedback loop. Synthetic task/reasoning rows; no model, no network, isolated EVOLVE_ROOT."""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

NOW = 2_000_000_000.0


@pytest.fixture()
def F(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, proposals, store
    from evolve.orchestrator import feedback, reason, tasks, workspace
    monkeypatch.setattr(tasks.gate, "allowed", lambda: True)
    monkeypatch.setattr(feedback.gate, "allowed", lambda: True)
    return type("F", (), dict(fb=feedback, reason=reason, tasks=tasks, ws=workspace, store=store, proposals=proposals, audit=audit))


def task(F, kind="k", status="done", expected=1.0, actual=1.0, yields=0, attempts=1, error=None, result=None, age_h=1, title=None, queued_reason=None):
    ev = {"ok": status == "done", "expected_seconds": expected, "actual_seconds": actual, "slow": actual > 2 * expected} if status in ("done", "failed", "timed_out") else None
    with F.tasks._conn() as c:
        return c.execute("INSERT INTO orch_tasks (created, updated, kind, title, status, evaluation, yields, attempts, error, result, deferred_reason, priority) VALUES (?,?,?,?,?,?,?,?,?,?,?,5)",
                         (NOW - age_h * 3600, NOW, kind, title or f"{kind}-{time.time_ns()}", status, json.dumps(ev) if ev else None, yields, attempts, error,
                          json.dumps(result) if result is not None else None, queued_reason)).lastrowid


def rlog(F, pathway="system1", conf=0.9, needs_review=0, verdict=None, independent=1, calls=1, ms=1000, qhash=None, cache_hit=0):
    with F.reason._conn() as c:
        c.execute("INSERT INTO orch_reason_log (t, task_id, qhash, pathway, providers, calls, ms, confidence, claim_class, triggers, verdict, independent, needs_review, cache_hit, degraded) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (NOW - 3600, None, qhash or f"h{time.time_ns()}", pathway, "local-ollama", calls, ms, conf, "inferred", "[]", verdict, independent, needs_review, cache_hit, "[]"))


def kinds(F):
    return {f["kind"] for f in F.fb.detect(now=NOW)["findings"]}


# ---------- honesty: no data, no finding ----------
def test_no_data_no_findings_and_it_says_what_is_missing(F):
    for _ in range(4):
        task(F, "k", "failed", error="ValueError: x")
    d = F.fb.detect(now=NOW)
    assert d["findings"] == [] and any("1 more finished" in n for n in d["need_more_data"])
    for _ in range(3):
        rlog(F, "system2", needs_review=1)
    assert F.fb.detect(now=NOW)["findings"] == []


def test_healthy_system_has_no_findings(F):
    for _ in range(10):
        task(F, "k", "done", expected=1, actual=1.1)
        rlog(F, "system1")
    assert F.fb.detect(now=NOW)["findings"] == []


# ---------- expected vs actual ----------
def test_slow_kind_found_with_the_numbers(F):
    for i in range(6):
        task(F, "slowk", "done", expected=1, actual=5 if i < 4 else 1)
    f = next(f for f in F.fb.detect(now=NOW)["findings"] if f["kind"] == "slow_kind")
    assert f["metric"]["median_actual_s"] == 5 and f["metric"]["median_expected_s"] == 1 and f["metric"]["slow_share"] >= 0.3 and f["severity"] == "low"


def test_failing_kind_and_severity(F):
    for i in range(6):
        task(F, "bad", "failed" if i < 4 else "done", error="OSError: disk")
    f = next(f for f in F.fb.detect(now=NOW)["findings"] if f["kind"] == "failing_kind")
    assert f["severity"] == "high" and tuple(f["metric"]["top_errors"][0]) == ("OSError", 4)
    for i in range(6):
        task(F, "meh", "failed" if i < 2 else "done", error="X: y")
    sub = [f for f in F.fb.detect(now=NOW)["findings"] if f["subject"] == "meh"]
    assert sub and sub[0]["severity"] == "medium"


def test_timeouts_found(F):
    for i in range(6):
        task(F, "tk", "timed_out" if i < 3 else "done", error="no result within 5 s")
    assert "timeouts" in kinds(F)


def test_yield_pressure_found(F):
    for _ in range(6):
        task(F, "ym", "done", yields=2, attempts=1)
    assert "yield_pressure" in kinds(F)


def test_starved_queue_found_with_reasons(F):
    for _ in range(3):
        task(F, "q", "queued", age_h=30, queued_reason="waiting: conversation")
    f = next(f for f in F.fb.detect(now=NOW)["findings"] if f["kind"] == "starved_queue")
    assert f["metric"]["waiting"] == 3 and f["metric"]["oldest_h"] >= 30 and f["metric"]["reasons"][0][0].startswith("waiting")


# ---------- reasoning ----------
def test_unresolved_deliberation_reports_resolution_not_speed(F):
    for i in range(6):
        rlog(F, "system2", needs_review=1 if i < 4 else 0, verdict="agree", calls=3, ms=15000, conf=0.3)
    f = next(f for f in F.fb.detect(now=NOW)["findings"] if f["kind"] == "deliberation_unresolved")
    assert f["metric"]["s2_resolved"] == 2 and f["metric"]["avg_ms_s2"] == 15000 and "isn't resolving" in f["detail"]
    assert "faster" not in f["detail"] and "longer" not in f["detail"]


def test_fast_wrong_and_slow_right_are_not_ranked_by_time(F):
    for _ in range(6):
        rlog(F, "system2", needs_review=0, verdict="agree", ms=90000, calls=3)
        rlog(F, "system1", ms=300)
    assert "deliberation_unresolved" not in kinds(F) and "over_escalation" not in kinds(F)


def test_over_escalation_needs_enough_volume(F):
    for _ in range(4):
        rlog(F, "system1")
    for _ in range(6):
        rlog(F, "system2", needs_review=0, verdict="agree")
    assert "over_escalation" in kinds(F)
    # cache hits are not model work: they don't count as answers
    for _ in range(20):
        rlog(F, "system1", cache_hit=1)
    assert F.fb.reasoning_stats(now=NOW)["cache_hits"] == 20 and F.fb.reasoning_stats(now=NOW)["answers"] == 10


def test_draft_overturned_and_no_independent_review(F):
    for i in range(6):
        rlog(F, "system2", verdict="disagree" if i < 3 else "agree", independent=0, needs_review=0)
    k = kinds(F)
    assert "draft_overturned" in k and "no_independent_review" in k


def test_stuck_question_uses_hashes_only(F):
    for _ in range(3):
        rlog(F, "system2", qhash="abcdef1234567890", needs_review=1)
    f = next(f for f in F.fb.detect(now=NOW)["findings"] if f["kind"] == "stuck_question")
    assert f["subject"] == "abcdef123456" and f["metric"] == {"asked": 3, "unresolved": 3}      # a hash prefix and two counts: no question text exists to leak


# ---------- knowledge gaps ----------
def gap_task(F, title, evidence=0, contradiction=False, cls="speculative", review=True):
    tid = task(F, "reason", "done", title=title, result={"needs_review": review, "claim_class": cls})
    for i in range(evidence):
        F.ws.add(tid, "evidence", "something", confidence=0.6)
    if contradiction:
        e = F.ws.add(tid, "evidence", "A", confidence=0.5)["id"]
        F.ws.add(tid, "evidence", "not A", confidence=0.5, contradicts=e)
    return tid


def test_gaps_found_only_for_uncertain_unsupported_reasoning(F):
    g1 = gap_task(F, "What is the Tower's idle power draw?")
    gap_task(F, "Answered fine", evidence=2, cls="inferred", review=False)
    gap_task(F, "Has evidence, flagged anyway", evidence=2, review=True)
    g4 = gap_task(F, "Conflicting sources", evidence=0, contradiction=True)
    got = {g["task_id"]: g["why"] for g in F.fb.find_gaps(now=NOW)}
    assert set(got) == {g1, g4} and got[g1] == "no evidence to answer from" and got[g4] == "unresolved contradiction"


def test_private_looking_gap_titles_are_not_recorded(F):
    gap_task(F, "Call the loved one at 555-555-0100 about it")
    F.fb.analyze(now=NOW)
    assert F.fb.report()["gaps"] == []


def test_gaps_become_a_finding_but_are_never_queued_automatically(F, monkeypatch):
    queued = []
    from evolve import curiosity
    monkeypatch.setattr(curiosity, "enqueue", lambda *a, **k: queued.append((a, k)) or {"ok": True, "id": 7})
    for i in range(3):
        gap_task(F, f"Unknown thing {i}")
    F.fb.analyze(now=NOW)
    F.fb.propose(now=NOW)
    assert queued == [] and "knowledge_gaps" in {f["kind"] for f in F.fb.report()["findings"]}
    gid = F.fb.report()["gaps"][0]["id"]
    r = F.fb.queue_gap(gid, by="owner")
    assert r["ok"] and len(queued) == 1 and queued[0][1]["priority"] == 3 and queued[0][1]["origin"].startswith("orchestrator-gap")
    assert all(g["id"] != gid for g in F.fb.report()["gaps"])


# ---------- persistence ----------
def test_analyze_records_updates_and_clears(F):
    for i in range(6):
        task(F, "bad", "failed" if i < 4 else "done", error="OSError: x")
    r = F.fb.analyze(now=NOW)
    assert r["findings"] == 1
    f1 = F.fb.report()["findings"][0]
    F.fb.analyze(now=NOW + 60)
    f2 = F.fb.report()["findings"][0]
    assert f2["id"] == f1["id"] and f2["seen"] == 2                              # same finding, not a duplicate
    with F.tasks._conn() as c:
        c.execute("DELETE FROM orch_tasks")
    F.fb.analyze(now=NOW + 120)
    assert F.fb.report()["findings"] == []                                      # no longer true -> cleared
    assert F.fb.report(include_cleared=True)["findings"][0]["status"] == "cleared"


def test_dismiss(F):
    for i in range(6):
        task(F, "bad", "failed", error="OSError: x")
    F.fb.analyze(now=NOW)
    fid = F.fb.report()["findings"][0]["id"]
    assert F.fb.dismiss(fid) and F.fb.report()["findings"] == []
    F.fb.analyze(now=NOW + 60)
    assert F.fb.report()["findings"] == []                                      # dismissed stays dismissed


# ---------- proposals ----------
def seed_findings(F, n):
    for k in range(n):
        for i in range(6):
            task(F, f"bad{k}", "failed" if i < 4 else "done", error="OSError: x")
    F.fb.analyze(now=NOW)


def test_proposals_are_limited_deduped_and_change_nothing(F):
    seed_findings(F, 5)
    r = F.fb.propose(now=NOW)
    assert len(r["created"]) == 3                                               # max 3 per run
    before = F.tasks.list_(limit=100)
    r2 = F.fb.propose(now=NOW)
    assert len(r2["created"]) == 2 and not any(c["proposal"] in [x["proposal"] for x in r["created"]] for c in r2["created"])
    props = F.proposals.__dict__["store"].proposals("pending", 50)
    assert len(props) == 5 and all(p["risk_class"] in ("low", "production") and p["risk_class"] != "protected" for p in props)
    assert "Nothing to roll back" in props[0]["rollback"] and "OSError" in props[0]["benchmark"]
    assert F.tasks.list_(limit=100) == before                                  # no task or setting changed
    assert F.fb.propose(now=NOW)["created"] == []                              # all already proposed


def test_rejected_proposal_is_not_re_proposed_for_14_days(F):
    seed_findings(F, 1)
    pid = F.fb.propose(now=NOW)["created"][0]["proposal"]
    with F.store.conn() as c:
        c.execute("UPDATE proposals SET status='rejected', decided=? WHERE id=?", (NOW - 86400, pid))
        c.execute("UPDATE orch_feedback SET status='open', proposal_id=NULL")
    r = F.fb.propose(now=NOW)
    assert r["created"] == [] and r["skipped"][0]["why"] == "rejected in the last 14 days"
    with F.store.conn() as c:
        c.execute("UPDATE proposals SET decided=? WHERE id=?", (NOW - 20 * 86400, pid))
    assert len(F.fb.propose(now=NOW)["created"]) == 1


def test_low_severity_findings_are_reported_but_not_proposed(F):
    for i in range(6):
        task(F, "slowk", "done", expected=1, actual=5)
    F.fb.analyze(now=NOW)
    assert F.fb.report()["findings"][0]["severity"] == "low" and F.fb.propose(now=NOW)["created"] == []


def test_closed_gate_files_nothing(F, monkeypatch):
    seed_findings(F, 1)
    monkeypatch.setattr(F.fb.gate, "allowed", lambda: False)
    assert F.fb.propose(now=NOW)["ok"] is False
    assert not F.fb.queue_gap(1)["ok"]


def test_only_pin_gated_status_is_pending(F):
    seed_findings(F, 1)
    F.fb.propose(now=NOW)
    assert all(p["status"] == "pending" for p in F.store.proposals(None, 50))
    assert F.audit.verify()["ok"]


# ---------- engine ----------
def test_handler_runs_in_the_engine_and_only_proposes_when_asked(F, monkeypatch):
    from evolve.orchestrator import resources
    monkeypatch.setattr(resources.gate, "allowed", lambda: True)
    monkeypatch.setattr(resources.config, "load", lambda: {"tower": {"use": False}})
    F.tasks.set_engine(True)
    pr = {"mac": lambda: {"reachable": True, "free_percent": 60, "total_gb": 16},
          "scheduler": lambda: {"reachable": True, "background": "allowed", "reason": None, "running": [], "memory_free_percent": 60, "min_free_percent": 10},
          "ollama": lambda: {"reachable": True, "resident": [], "resident_gb": 0.0}, "tower": lambda: {"online": False, "reason": "", "trusted_gpu": None}}
    seed_findings(F, 1)
    tid = F.tasks.submit("feedback_review", "review")["id"]
    F.tasks.tick(probes=pr, yield_probe=lambda: None)
    t = F.tasks.get(tid)
    assert t["status"] == "done" and t["result"]["findings"] >= 1 and "proposals" not in t["result"]
    assert F.store.proposals("pending", 10) == []
    tid2 = F.tasks.submit("feedback_review", "review+propose", params={"propose": True})["id"]
    F.tasks.tick(probes=pr, yield_probe=lambda: None)
    assert len(F.tasks.get(tid2)["result"]["proposals"]) == 1


def test_stays_off_the_reply_path_and_supervisor():
    root = Path(__file__).resolve().parents[1] / "evolve"
    src = (root / "orchestrator" / "feedback.py").read_text()
    assert "core.server" not in src and "core.llm" not in src and "tunables" not in src and "set_tunable" not in src
    assert "orchestrator" not in (root / "supervisor.py").read_text()
