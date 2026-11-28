"""Orchestrator step 2.3: task engine + shared workspace. Fake handlers and fake probes; no model, no network, no Tower, isolated EVOLVE_ROOT."""
import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def T(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import gate
    from evolve.orchestrator import resources, tasks, workspace
    monkeypatch.setattr(tasks, "YIELD_CHECK_S", 0.0)
    monkeypatch.setattr(resources, "tower_vram_gb", lambda cfg=None: 10.0)
    monkeypatch.setattr(tasks.gate, "allowed", lambda: True)
    monkeypatch.setattr(resources.gate, "allowed", lambda: True)
    monkeypatch.setattr(resources.config, "load", lambda: {"tower": {"use": True}})
    tasks.set_engine(True, "owner")
    return type("T", (), dict(tasks=tasks, ws=workspace, resources=resources, gate=gate, root=tmp_path))


def probes(free=60, sched="allowed", reason=None, tower=True):
    return {"mac": lambda: {"reachable": True, "free_percent": free, "total_gb": 16},
            "scheduler": lambda: {"reachable": True, "background": sched, "reason": reason, "running": [], "memory_free_percent": free, "min_free_percent": 10},
            "ollama": lambda: {"reachable": True, "resident": [], "resident_gb": 0.0},
            "tower": lambda: {"online": tower, "reason": "", "trusted_gpu": "RX 6700"}}


def reg(T, kind, fn, **kw):
    kw.setdefault("needs_model", False)
    kw.setdefault("timeout_s", 5)
    T.tasks.register(T.tasks.Handler(kind, fn, **kw))


def run_ticks(T, n=1, **kw):
    return [T.tasks.tick(probes=kw.pop("probes", probes()), yield_probe=kw.pop("yield_probe", lambda: None)) for _ in range(n)]


def test_engine_paused_by_default_and_nothing_runs(T):
    T.tasks.set_engine(False)
    reg(T, "k", lambda c: {"ok": True})
    tid = T.tasks.submit("k", "a")["id"]
    r = T.tasks.tick(probes=probes())
    assert r["why"] == "engine paused" and T.tasks.get(tid)["status"] == "queued"


def test_fresh_database_engine_is_paused(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path / "fresh"))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve.orchestrator import tasks
    assert tasks.engine_state()["running"] is False


def test_submit_validation_and_dedupe(T):
    reg(T, "k", lambda c: {"ok": True}, priority=5)
    assert not T.tasks.submit("nope", "x")["ok"]
    assert not T.tasks.submit("k", "x", person="mallory")["ok"]
    a = T.tasks.submit("k", "same", priority=99)
    assert a["ok"] and a["priority"] == 9                              # clamped 1-9
    b = T.tasks.submit("k", "same")
    assert b["duplicate"] and b["id"] == a["id"]
    assert not T.tasks.submit("k", "x", params={"big": "y" * 3000})["ok"]
    T.tasks.cancel(a["id"])
    assert T.tasks.get(a["id"])["status"] == "cancelled"


def test_closed_gate_refuses_submit_and_tick(T, monkeypatch):
    reg(T, "k", lambda c: {"ok": True})
    tid = T.tasks.submit("k", "a")["id"]
    monkeypatch.setattr(T.tasks.gate, "allowed", lambda: False)
    assert not T.tasks.submit("k", "b")["ok"]
    assert T.tasks.tick(probes=probes())["why"] == "Echo Evolve is closed"
    assert T.tasks.get(tid)["status"] == "queued"
    assert not T.tasks.set_engine(True)["ok"]


def test_priority_then_age_one_per_place(T):
    order = []
    reg(T, "k", lambda c: order.append(c.task["title"]) or {"ok": True})
    for title, pr in (("low", 2), ("high", 9), ("mid1", 5), ("mid2", 5)):
        T.tasks.submit("k", title, priority=pr)
    r = run_ticks(T, 4)
    assert order == ["high", "mid1", "mid2", "low"]
    assert any("slot already in use" in d["why"] for d in r[0]["deferred"])        # one local task at a time


def test_model_task_waits_for_conversation_then_runs(T):
    reg(T, "m", lambda c: {"ok": True}, needs_model=True, prefers="local", tower_ok=False)
    tid = T.tasks.submit("m", "think")["id"]
    r = T.tasks.tick(probes=probes(sched="waiting", reason="conversation"), yield_probe=lambda: None)
    assert r["started"] == [] and "conversation" in T.tasks.get(tid)["deferred_reason"]
    run_ticks(T)
    assert T.tasks.get(tid)["status"] == "done"


def test_nothing_starts_at_critical_memory(T):
    reg(T, "k", lambda c: {"ok": True})
    tid = T.tasks.submit("k", "a")["id"]
    r = T.tasks.tick(probes=probes(free=8), yield_probe=lambda: None)
    assert r["started"] == [] and T.tasks.get(tid)["status"] == "queued" and "memory" in T.tasks.get(tid)["deferred_reason"]


def test_tower_offline_task_runs_locally_or_waits_never_lost(T):
    reg(T, "t", lambda c: {"ok": True}, needs_model=True, prefers="tower", vram_gb=8)
    tid = T.tasks.submit("t", "heavy")["id"]
    run_ticks(T, probes=probes(tower=False))
    assert T.tasks.get(tid)["status"] == "done" and T.tasks.get(tid)["where_run"] == "local"
    tid2 = T.tasks.submit("t", "heavy2")["id"]
    T.tasks.tick(probes=probes(tower=False, sched="waiting", reason="conversation"), yield_probe=lambda: None)
    assert T.tasks.get(tid2)["status"] == "queued"
    run_ticks(T)                                                       # Tower is back
    assert T.tasks.get(tid2)["status"] == "done" and T.tasks.get(tid2)["where_run"] == "tower"


def test_parallel_on_different_places(T):
    def slow(c):
        time.sleep(0.35)
        return {"ok": True}
    reg(T, "a", slow, needs_model=True, prefers="local", tower_ok=False)
    reg(T, "b", slow, needs_model=True, prefers="tower", local_ok=False, vram_gb=4)
    ia, ib = T.tasks.submit("a", "A")["id"], T.tasks.submit("b", "B")["id"]
    t0 = time.time()
    r = run_ticks(T)[0]
    assert time.time() - t0 < 0.65 and {s["where"] for s in r["started"]} == {"local", "tower"}
    assert T.tasks.get(ia)["status"] == T.tasks.get(ib)["status"] == "done"


def test_timeout_sets_cancel_and_marks_timed_out(T):
    stopped = []
    def hang(c):
        try:
            while True:
                time.sleep(0.02)
                c.check()
        except T.tasks.Cancelled:
            stopped.append(1)
            raise
    reg(T, "h", hang, timeout_s=0.2)
    tid = T.tasks.submit("h", "hang")["id"]
    run_ticks(T)
    t = T.tasks.get(tid)
    assert t["status"] == "timed_out" and "0.2" in t["error"]
    time.sleep(0.1)
    assert stopped


def test_handler_failure_records_type_not_trace(T):
    def boom(c):
        raise ValueError("oops " + "x" * 500)
    reg(T, "f", boom)
    tid = T.tasks.submit("f", "fail")["id"]
    run_ticks(T)
    t = T.tasks.get(tid)
    assert t["status"] == "failed" and t["error"].startswith("ValueError") and len(t["error"]) <= 200 and "Traceback" not in t["error"]


def test_yield_to_conversation_requeues_without_counting_an_attempt(T):
    def work(c):
        for _ in range(5):
            c.check()
        return {"ok": True}
    reg(T, "m", work, needs_model=True, prefers="local", tower_ok=False)
    tid = T.tasks.submit("m", "think")["id"]
    T.tasks.tick(probes=probes(), yield_probe=lambda: "conversation")
    t = T.tasks.get(tid)
    assert t["status"] == "queued" and t["attempts"] == 0 and t["yields"] == 1 and "yielded: conversation" in t["deferred_reason"]
    run_ticks(T)
    assert T.tasks.get(tid)["status"] == "done"


def test_restart_safety_dead_process_requeued_then_failed(T):
    reg(T, "k", lambda c: {"ok": True}, max_attempts=2)
    tid = T.tasks.submit("k", "a")["id"]
    with T.tasks._conn() as c:
        c.execute("UPDATE orch_tasks SET status='running', pid=999999, attempts=1, lease_until=?, started=? WHERE id=?", (time.time() + 999, time.time(), tid))
    r = T.tasks.recover()
    assert r == [{"id": tid, "to": "queued", "why": "process gone"}] and T.tasks.get(tid)["status"] == "queued"
    with T.tasks._conn() as c:
        c.execute("UPDATE orch_tasks SET status='running', pid=999999, attempts=2 WHERE id=?", (tid,))
    assert T.tasks.recover()[0]["to"] == "failed"
    assert "out of attempts" in T.tasks.get(tid)["error"]


def test_restart_safety_live_process_with_valid_lease_is_left_alone_expired_lease_is_not(T):
    reg(T, "k", lambda c: {"ok": True})
    tid = T.tasks.submit("k", "a")["id"]
    with T.tasks._conn() as c:
        c.execute("UPDATE orch_tasks SET status='running', pid=?, attempts=1, lease_until=? WHERE id=?", (os.getpid(), time.time() + 100, tid))
    assert T.tasks.recover() == []
    assert T.tasks.recover(now=time.time() + 500)[0]["why"] == "lease expired"


def test_tasks_survive_a_reload_of_the_modules(T, monkeypatch):
    reg(T, "k", lambda c: {"ok": True})
    tid = T.tasks.submit("k", "persist", priority=7)["id"]
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve.orchestrator import tasks as t2
    t = t2.get(tid)
    assert t["title"] == "persist" and t["priority"] == 7 and t["status"] == "queued"


def test_decompose_waits_for_children_then_settles(T):
    reg(T, "child", lambda c: {"ok": True})
    reg(T, "parent", lambda c: {"ok": True}, decompose=lambda t: [{"kind": "child", "title": "c1"}, {"kind": "child", "title": "c2"}])
    pid = T.tasks.submit("parent", "big")["id"]
    for _ in range(8):
        run_ticks(T)
        if T.tasks.get(pid)["status"] in T.tasks.TERMINAL:
            break
    p = T.tasks.get(pid)
    assert p["status"] == "done" and p["result"] == {"children": {"done": 2}}
    assert len(T.tasks._children(pid)) == 2


def test_cancel_parent_cancels_children(T):
    reg(T, "child", lambda c: {"ok": True})
    reg(T, "parent", lambda c: {"ok": True}, decompose=lambda t: [{"kind": "child", "title": "c1"}])
    pid = T.tasks.submit("parent", "big")["id"]
    run_ticks(T)
    assert T.tasks.get(pid)["status"] == "waiting"
    T.tasks.cancel(pid)
    assert all(c["status"] == "cancelled" for c in T.tasks._children(pid))


def test_cancel_from_another_process_stops_a_running_task(T):
    started = threading.Event()
    def loop(c):
        started.set()
        for _ in range(200):
            time.sleep(0.02)
            c.check()
        return {"ok": True}
    reg(T, "l", loop, timeout_s=5)
    tid = T.tasks.submit("l", "loop")["id"]
    th = threading.Thread(target=run_ticks, args=(T,))
    th.start()
    started.wait(2)
    T.tasks.cancel(tid)
    th.join(5)
    assert T.tasks.get(tid)["status"] == "cancelled"


def test_evaluation_records_expected_vs_actual_and_can_fail_a_task(T):
    reg(T, "e", lambda c: {"ok": True, "n": 1}, expected_s=0.001, evaluate=lambda t, r: {"ok": False, "reason": "answer was empty"})
    tid = T.tasks.submit("e", "eval")["id"]
    run_ticks(T)
    t = T.tasks.get(tid)
    assert t["status"] == "failed" and "answer was empty" in t["error"]
    assert t["evaluation"]["expected_seconds"] == 0.001 and "actual_seconds" in t["evaluation"] and t["actual"]["where"] == "local"
    reg(T, "s", lambda c: time.sleep(0.05) or {"ok": True}, expected_s=0.01)
    sid = T.tasks.submit("s", "slow")["id"]
    run_ticks(T)
    assert T.tasks.get(sid)["status"] == "done" and T.tasks.get(sid)["evaluation"]["slow"] is True


def test_builtin_handlers_run(T):
    a = T.tasks.submit("selftest", "t", params={"say": "hi"})["id"]
    run_ticks(T)
    assert T.tasks.get(a)["result"] == {"ok": True, "echo": "hi"}


def test_audit_chain_intact_and_summary(T):
    from evolve import audit
    reg(T, "k", lambda c: {"ok": True})
    T.tasks.submit("k", "a")
    run_ticks(T)
    assert audit.verify()["ok"]
    s = T.tasks.summary()
    assert s["by_status"] == {"done": 1} and s["engine"]["running"] is True


def test_engine_code_stays_off_the_reply_path_and_supervisor():
    root = Path(__file__).resolve().parents[1] / "evolve"
    src = (root / "orchestrator" / "tasks.py").read_text() + (root / "orchestrator" / "workspace.py").read_text()
    assert "core.server" not in src and "core.llm" not in src and "core.dialogue" not in src
    assert "orchestrator" not in (root / "supervisor.py").read_text()


# ---- workspace ----
def new_task(T, person=None):
    reg(T, "k", lambda c: {"ok": True})
    return T.tasks.submit("k", f"t{time.time()}", person=person)["id"]


def test_workspace_unknown_task_and_kinds(T):
    assert not T.ws.add(9999, "note", "x")["ok"]
    t = new_task(T)
    assert not T.ws.add(t, "gossip", "x")["ok"]
    assert T.ws.add(t, "note", "ok")["ok"]


def test_workspace_cannot_assign_verified_or_user_provided(T):
    t = new_task(T)
    for cls in ("verified", "user_provided"):
        r = T.ws.add(t, "evidence", "claim", claim_class=cls, confidence=0.99)
        assert not r["ok"] and "earned elsewhere" in r["why"]
    r = T.ws.add(t, "evidence", "claim", confidence=0.8)
    assert r["claim_class"] == "inferred" and r["confidence"] == 0.8


def test_dream_and_hypothesis_are_forced_speculative_and_capped(T):
    t = new_task(T)
    r = T.ws.add(t, "evidence", "idea", source="dream machine", claim_class="inferred", confidence=0.95)
    assert r["claim_class"] == "speculative" and r["confidence"] == 0.5
    r = T.ws.add(t, "intermediate", "idea2", module="hypothesis-gen", confidence=0.9)
    assert r["claim_class"] == "speculative" and r["confidence"] == 0.5
    assert T.ws.add(t, "evidence", "x", claim_class="speculative", confidence=2)["confidence"] == 0.5
    assert T.ws.add(t, "evidence", "y", confidence=-3)["confidence"] == 0.0


def owners(T, monkeypatch, table):
    """Replace the classifier with a table ref -> owner (anything not listed is unknown)."""
    from evolve import ownership

    def fake(ref):
        o = table.get(str(ref).split(":")[-1], "unknown")
        return {"id": f"memory:{str(ref).split(':')[-1]}", "owner": o, "audience": list(ownership.AUDIENCE[o]), "reasons": ["test"], "mentions_loved_one": False}
    monkeypatch.setattr(T.ws, "classify_memory_id", fake)


TABLE = {"1": "owner", "2": "loved_one", "3": "shared", "4": "echo"}          # 5 and anything else: unknown


def test_memory_refs_for_a_owner_task_only_take_what_owner_may_see(T, monkeypatch):
    owners(T, monkeypatch, TABLE)
    tb = new_task(T, "owner")
    r = T.ws.add(tb, "memory_ref", ref="1")
    assert r["ok"] and T.ws.entries(tb, "memory_ref")[0]["owner"] == "owner"                 # the stored owner is the DERIVED one
    for ref in ("3", "4", "memory:3"):
        assert T.ws.add(tb, "memory_ref", ref=ref)["ok"]
    for ref in ("2", "5", "99"):
        r = T.ws.add(tb, "memory_ref", ref=ref)
        assert not r["ok"] and "not for owner" in r["why"] and "sharing rule" in r["why"], ref


def test_memory_refs_for_a_loved_one_task_only_take_what_loved_one_may_see(T, monkeypatch):
    owners(T, monkeypatch, TABLE)
    tl = new_task(T, "loved_one")
    assert T.ws.add(tl, "memory_ref", ref="2")["ok"] and T.ws.add(tl, "memory_ref", ref="3")["ok"]
    for ref in ("1", "5"):
        assert not T.ws.add(tl, "memory_ref", ref=ref)["ok"]


def test_echo_evolve_internal_tasks_only_take_what_is_meant_for_both(T, monkeypatch):
    owners(T, monkeypatch, TABLE)
    tn, ts = new_task(T, None), new_task(T, "shared")
    for t in (tn, ts):
        assert T.ws.add(t, "memory_ref", ref="3")["ok"] and T.ws.add(t, "memory_ref", ref="4")["ok"]
        for ref in ("1", "2", "5"):
            assert not T.ws.add(t, "memory_ref", ref=ref)["ok"], (t, ref)                     # no person set is NOT "no restriction" any more


def test_a_declared_owner_is_never_trusted(T, monkeypatch):
    owners(T, monkeypatch, TABLE)
    tb = new_task(T, "owner")
    r = T.ws.add(tb, "memory_ref", ref="2", owner="owner")                                    # claims a the loved one memory is the owner's
    assert not r["ok"] and "does not match" in r["why"] and T.ws.entries(tb, "memory_ref") == []
    assert T.ws.add(tb, "memory_ref", ref="1", owner="owner")["ok"]                            # a correct declaration is fine
    assert not T.ws.add(tb, "memory_ref", owner="owner")["ok"]                                 # an id is required


def test_the_real_classifier_is_used_by_default(T):
    assert T.ws.classify_memory_id.__module__.endswith("workspace")
    tb = new_task(T, "owner")
    r = T.ws.add(tb, "memory_ref", ref="not-a-number")                                         # not a memory id -> unknown -> refused, never an exception
    assert not r["ok"]


def test_contradictions_and_summary(T):
    t = new_task(T)
    a = T.ws.add(t, "evidence", "A is true", confidence=0.7)["id"]
    b = T.ws.add(t, "evidence", "A is false", confidence=0.4, contradicts=a)["id"]
    T.ws.add(t, "evidence", "maybe", claim_class="speculative", confidence=0.3)
    s = T.ws.summary(t)
    assert s["unresolved_contradictions"] == [b] and s["weakest_class"] == "speculative" and s["min_confidence"] == 0.3
    assert s["by_kind"]["evidence"] == 3
    T.ws.resolve(b)
    assert T.ws.summary(t)["unresolved_contradictions"] == []


def test_content_is_clipped_and_core_context_is_ids_only(T):
    t = new_task(T)
    T.ws.add(t, "note", "z" * 5000)
    assert len(T.ws.entries(t)[0]["content"]) == 1500
    snap = {"focus": {"memory_ids": [3, 5, 8], "entities": ["the loved one", "Milo"]}, "conversation": {"active_thread": "garden plan"}, "unresolved_questions": {"open": 2}}
    r = T.ws.attach_core_context(t, snap)
    assert r["ok"]
    txt = T.ws.entries(t, "context")[0]["content"]
    assert "3, 5, 8" in txt and "the loved one" not in txt and "Milo" not in txt and "garden" not in txt
