"""Directive Stage 3 step 3.5: procedural statistics. Synthetic per-turn records (no text); isolated EVOLVE_ROOT; report only."""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
NOW = 2_000_000_000.0
DAY = 86400.0


@pytest.fixture()
def P(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import gate, lessons
    from evolve.orchestrator import feedback, procedures, reason, tasks
    for mod in (gate, procedures.gate, tasks.gate):
        monkeypatch.setattr(mod, "allowed", lambda: True)
    monkeypatch.setattr(lessons, "_lessons", lambda root=None: [])
    monkeypatch.setattr(lessons, "_verdicts", lambda root=None: {})
    tasks.register(tasks.Handler("k", lambda c: {"ok": True}, needs_model=False))
    return type("P", (), dict(p=procedures, fb=feedback, tasks=tasks, reason=reason, lessons=lessons, root=tmp_path))


def rec(kind="chat", tools=(), route="llm", speaker="owner", age_days=1.0, first=4000, total=9000, calls=1, prompt=3000):
    return {"started": NOW - age_days * DAY, "route": route, "speaker": speaker, "plan": {"kind": kind}, "tools": list(tools), "llm_calls": calls, "first_ms": first, "total_ms": total, "prompt_tokens": prompt}


def many(n, **kw):
    return [rec(**kw) for _ in range(n)]


def by(data, name):
    return next(p for p in data["conversation"] if p["name"] == name)


# ---------- conversation procedures ----------
def test_signatures_counts_and_success(P):
    rs = many(6, kind="research", tools=["web_search:ok", "read_webpage:ok"]) + many(2, kind="research", tools=["web_search:ok", "read_webpage:error"]) + many(5, kind="chat")
    rs.append(rec(kind="chat", route="llm_error"))
    d = P.p.collect("owner", records=rs, now=NOW)
    r = by(d, "research: web_search → read_webpage")
    assert (r["n"], r["successes"], r["rate"], r["enough"]) == (8, 6, 0.75, True) and r["failing_tools"] == [("read_webpage", 2)]
    c = by(d, "chat: (no tools)")
    assert (c["n"], c["successes"]) == (6, 5)                                                    # the llm_error turn counts as a failure
    assert d["turns"] == 14


def test_non_llm_turns_are_not_procedures(P):
    d = P.p.collect("owner", records=many(6, route="plugin_fast") + many(6, route="music"), now=NOW)
    assert d["conversation"] == [] and d["turns"] == 12


def test_a_rate_needs_five_runs(P):
    d = P.p.collect("owner", records=many(4, kind="a") + many(5, kind="b"), now=NOW)
    a, b = by(d, "a: (no tools)"), by(d, "b: (no tools)")
    assert a["rate"] is None and a["enough"] is False and a["successes"] == 4                    # the count is shown, the rate is not claimed
    assert b["rate"] == 1.0 and b["enough"] is True
    assert "a: (no tools)" in P.p.report("owner", records=many(4, kind="a"), now=NOW)["not_enough_runs"]


def test_last_used_first_used_and_recent_runs(P):
    rs = [rec(age_days=a) for a in (0.5, 2, 6.9, 7.1, 20)]
    c = P.p.collect("owner", records=rs, now=NOW)["conversation"][0]
    assert c["last_used"] == NOW - 0.5 * DAY and c["first_used"] == NOW - 20 * DAY and c["recent_runs"] == 3


def test_costs_are_medians_and_calls_are_means(P):
    rs = [rec(first=1000, total=2000, calls=1, prompt=100), rec(first=3000, total=6000, calls=2, prompt=300), rec(first=9000, total=18000, calls=3, prompt=900)] + many(2, first=None, total=None)
    c = P.p.collect("owner", records=rs, now=NOW)["conversation"][0]["cost"]
    assert c["first_ms_median"] == 3000 and c["total_ms_median"] == 6000 and c["prompt_tokens_median"] == 900         # [100, 300, 900, 3000, 3000]
    assert c["llm_calls_mean"] == round((1 + 2 + 3 + 1 + 1) / 5, 2)


def test_skills_flags_are_core_skills_own_and_informational(P):
    good = many(6, kind="research", tools=["web_search:ok"], calls=2)
    f = by(P.p.collect("owner", records=good, now=NOW), "research: web_search")["skills_flags"]
    assert f == {"candidate": True, "could_shortcut": True}
    few = by(P.p.collect("owner", records=many(3, kind="research", tools=["web_search:ok"]), now=NOW), "research: web_search")["skills_flags"]
    assert few["candidate"] is False
    notools = by(P.p.collect("owner", records=many(9, calls=2), now=NOW), "chat: (no tools)")["skills_flags"]
    assert notools == {"candidate": False, "could_shortcut": False}


# ---------- the loved one ----------
def test_loved_one_turns_never_reach_a_non_loved_one_view(P):
    rs = many(6, kind="chat", speaker="owner") + many(3, kind="chat", speaker="typed") + many(2, kind="chat", speaker="unknown") + many(7, kind="teach", tools=["nt_x_do:ok"], speaker="loved_one")
    for viewer in ("owner", None):
        d = P.p.collect(viewer, records=rs, now=NOW)
        assert d["turns"] == 11 and d["withheld_turns"] == 7 and [p["name"] for p in d["conversation"]] == ["chat: (no tools)"]
        assert "nt_x_do" not in json.dumps(d)
    lo = P.p.collect("loved_one", records=rs, now=NOW)
    assert lo["turns"] == 7 and lo["withheld_turns"] == 11 and [p["name"] for p in lo["conversation"]] == ["teach: nt_x_do"] and lo["tasks"] == [] and lo["rules"] == []


def test_the_stored_history_never_contains_loved_one(P):
    rs = many(6, kind="chat") + many(7, kind="teach", tools=["nt_secret_tool:ok"], speaker="loved_one")
    assert P.p.snapshot(NOW, rs)["ok"]
    with P.p._conn() as c:
        names = [r[0] for r in c.execute("SELECT name FROM orch_procstat")]
    assert names == ["chat: (no tools)"] and "nt_secret_tool" not in json.dumps(names)
    P.p.report("loved_one", records=rs, now=NOW)
    with P.p._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM orch_procstat").fetchone()[0] == 1                # the loved one's live view stores nothing


# ---------- task procedures and rules ----------
def finished(P, kind, status, seconds=2.0, expected=1.0, age_h=1):
    with P.tasks._conn() as c:
        ev = {"ok": status == "done", "expected_seconds": expected, "actual_seconds": seconds, "slow": seconds > 2 * expected}
        return c.execute("INSERT INTO orch_tasks (created, updated, finished, kind, title, status, evaluation, yields, attempts, priority) VALUES (?,?,?,?,?,?,?,0,1,5)",
                         (NOW - age_h * 3600, NOW, NOW - age_h * 3600, kind, f"{kind}{time.time_ns()}", status, json.dumps(ev))).lastrowid


def test_task_procedures_use_the_task_table_and_count_model_calls(P):
    ids = [finished(P, "reason", "done" if i < 4 else "failed") for i in range(6)]
    with P.reason._conn() as c:
        for i in ids[:3]:
            c.execute("INSERT INTO orch_reason_log (t, task_id, qhash, pathway, providers, calls, ms, confidence, claim_class, triggers, verdict, independent, needs_review, cache_hit, degraded) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (NOW, i, "h", "system2", "local", 3, 9000, 0.4, "inferred", "[]", None, 1, 0, 0, "[]"))
    t = next(x for x in P.p.collect("owner", records=[], now=NOW)["tasks"] if x["name"] == "reason")
    assert (t["n"], t["successes"], t["rate"]) == (6, 4, round(4 / 6, 3)) and t["cost"]["model_calls"] == 9 and t["cost"]["median_seconds"] == 2.0 and t["last_used"] == NOW - 3600


def test_reply_rules_with_their_verdicts_inactive_ones_left_out(P, monkeypatch):
    monkeypatch.setattr(P.lessons, "_lessons", lambda root=None: [{"id": 1, "active": True}, {"id": 2, "active": False}, {"id": 3}])
    monkeypatch.setattr(P.lessons, "_verdicts", lambda root=None: {1: "working"})
    rules = P.p.collect("owner", records=[], now=NOW)["rules"]
    assert [(r["name"], r["verdict"]) for r in rules] == [("reply rule #1", "working"), ("reply rule #3", "unknown")]


# ---------- snapshots and trends ----------
def test_one_snapshot_per_day_and_pruning(P):
    rs = many(6)
    assert P.p.snapshot(NOW, rs)["rows"] == 1 and P.p.snapshot(NOW + 3600, rs)["rows"] == 1
    assert len(P.p.history("conversation", "chat: (no tools)")) == 1                              # re-running the same day replaces, never duplicates
    P.p.snapshot(NOW + 200 * DAY, rs)
    days = [h["day"] for h in P.p.history("conversation", "chat: (no tools)")]
    assert len(days) == 1                                                                         # the first one is older than 120 days and was pruned


def test_a_closed_gate_stores_nothing(P, monkeypatch):
    monkeypatch.setattr(P.p.gate, "allowed", lambda: False)
    assert not P.p.snapshot(NOW, many(6))["ok"] and P.p.trends() == []


def snap_pair(P, old_ok, old_n, new_ok, new_n):
    mk = lambda ok, n: [rec(tools=["t:ok"] if i < ok else ["t:error"], kind="x") for i in range(n)]    # noqa: E731
    P.p.snapshot(NOW, mk(old_ok, old_n))
    P.p.snapshot(NOW + DAY, mk(new_ok, new_n))
    return P.p.trends()[0]


@pytest.mark.parametrize("old,new,verdict", [((5, 10), (9, 10), "improving"), ((9, 10), (5, 10), "degrading"), ((8, 10), (9, 10), "steady"), ((10, 10), (9, 10), "steady"),
                                             ((20, 20), (17, 20), "degrading"), ((20, 20), (18, 20), "steady"), ((14, 20), (17, 20), "improving"), ((14, 20), (16, 20), "steady")])    # 15 points is the line
def test_trend_calls_only_real_movement(P, old, new, verdict):
    t = snap_pair(P, old[0], old[1], new[0], new[1])
    assert t["verdict"] == verdict and t["previous_day"] is not None


def test_trend_refuses_to_judge_thin_data(P):
    assert snap_pair(P, 2, 4, 4, 4)["verdict"] == "not enough runs to say"
    assert P.p.trends()[0]["delta"] is None


def test_first_snapshot_and_new_procedure(P):
    P.p.snapshot(NOW, many(6, kind="a"))
    assert P.p.trends()[0]["verdict"] == "no earlier snapshot"
    P.p.snapshot(NOW + DAY, many(6, kind="a") + many(6, kind="b"))
    v = {t["name"]: t["verdict"] for t in P.p.trends()}
    assert v["b: (no tools)"] == "new since the previous snapshot" and v["a: (no tools)"] == "steady"


def test_the_report_holds_it_all_and_says_it_changes_nothing(P):
    P.p.snapshot(NOW, many(6))
    r = P.p.report("owner", records=many(6), now=NOW)
    assert {"conversation", "tasks", "rules", "trends", "not_enough_runs", "note", "withheld_turns"} <= set(r) and "Report only" in r["note"]


# ---------- no promotion, ever ----------
def test_nothing_is_promoted_registered_or_changed(P):
    full = (Path(__file__).resolve().parents[1] / "evolve" / "orchestrator" / "procedures.py").read_text()
    src = full.split('"""', 2)[2]
    for bad in ("controller", "proposals", "def promote", "def apply", "tools.register", "lessons.json", "write_text", "memory.sqlite", "core.server", "core.llm", "subprocess", "os.system"):
        assert bad not in src, bad
    assert src.count("tasks.register(") == 1                                                      # only its own report-only task handler


def test_the_engine_can_run_the_snapshot_task(P, monkeypatch):
    from evolve.orchestrator import resources
    monkeypatch.setattr(resources.gate, "allowed", lambda: True)
    monkeypatch.setattr(resources.config, "load", lambda: {"tower": {"use": False}})
    P.tasks.set_engine(True)
    pr = {"mac": lambda: {"reachable": True, "free_percent": 60, "total_gb": 16},
          "scheduler": lambda: {"reachable": True, "background": "allowed", "reason": None, "running": [], "memory_free_percent": 60, "min_free_percent": 10},
          "ollama": lambda: {"reachable": True, "resident": [], "resident_gb": 0.0}, "tower": lambda: {"online": False, "reason": "", "trusted_gpu": None}}
    tid = P.tasks.submit("procedure_snapshot", "snap")["id"]
    P.tasks.tick(probes=pr, yield_probe=lambda: None)
    assert P.tasks.get(tid)["status"] == "done"


REAL = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not (REAL / "data" / "workspace.sqlite").is_file(), reason="no turn records here")
def test_real_records_smoke(P):
    from evolve import perf
    recs = perf.load(30, root=REAL)
    d = P.p.collect("owner", records=recs, now=time.time())
    assert d["turns"] + d["withheld_turns"] == len(recs) and d["withheld_turns"] == sum(1 for r in recs if r.get("speaker") == "loved_one")
    assert all(p["n"] >= 1 and 0 <= p["successes"] <= p["n"] for p in d["conversation"])
