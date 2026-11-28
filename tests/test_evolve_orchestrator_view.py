"""Orchestrator step 2.6a: the dashboard's data (view.py + status hook + in-core scheduler read + role table). Fake probes; no model, no network, isolated EVOLVE_ROOT."""
import json
import sys
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def V(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import status
    from evolve.orchestrator import health, registry, reason, resources, tasks, view
    monkeypatch.setattr(tasks.gate, "allowed", lambda: True)
    monkeypatch.setattr(resources.gate, "allowed", lambda: True)
    monkeypatch.setattr(resources.config, "load", lambda: {"tower": {"use": True}})
    monkeypatch.setattr(view.config, "load", lambda: {"tower": {"use": True}})
    monkeypatch.setattr(reason, "default_providers", lambda cfg=None: {})
    return type("V", (), dict(view=view, status=status, registry=registry, health=health, reason=reason, resources=resources, tasks=tasks))


def probes(free=60, sched="allowed", reason=None, tower=True, core=True):
    return {"mac": lambda: {"reachable": True, "free_percent": free, "total_gb": 16},
            "scheduler": (lambda: {"reachable": True, "background": sched, "reason": reason, "running": [], "memory_free_percent": free, "min_free_percent": 10}) if core
            else (lambda: {"reachable": False, "why": "core down"}),
            "ollama": lambda: {"reachable": True, "resident": [{"name": "qwen3.5:9b", "size_gb": 4.8, "until": None}], "resident_gb": 4.8},
            "tower": lambda: {"online": tower, "reason": "" if tower else "no answer", "trusted_gpu": "RX 6700" if tower else None}}


def test_snapshot_has_every_section_and_says_what_is_not_built(V):
    s = V.view.snapshot(probes())
    for k in ("modules", "by_state", "engine", "state_line", "tasks", "resources", "reasoning", "feedback", "warnings", "built", "cycles"):
        assert k in s, k
    assert s["built"] == {"model_lineage_registry": False, "generational_lineage": False, "reply_path_use": False, "engine_scheduled": False}
    assert s["engine"]["running"] is False and s["resources"]["tower"]["vram_budget_gb"] == 10.0 and s["resources"]["local"]["resident"][0]["name"] == "qwen3.5:9b"
    assert s["resources"]["sample_placement"]["where"] in ("local", "tower")
    assert {r["role"] for r in s["reasoning"]["roles"]} == {"system1", "system2", "evaluator"}


@pytest.mark.parametrize("kw,expect", [
    ({}, "Engine paused · Echo idle · memory ok · Tower online"),
    ({"sched": "waiting", "reason": "conversation"}, "Echo in conversation"),
    ({"sched": "waiting", "reason": "memory low (8% free)"}, "holding background work"),
    ({"tower": False}, "Tower unavailable"),
    ({"core": False}, "core not answering"),
    ({"free": 15}, "memory low"),
])
def test_state_line(V, kw, expect):
    assert expect in V.view.snapshot(probes(**kw))["state_line"]


def test_running_engine_shows_in_the_state_line(V):
    V.tasks.set_engine(True)
    assert V.view.snapshot(probes())["state_line"].startswith("Engine running")


def test_one_failing_section_does_not_blank_the_screen(V, monkeypatch):
    monkeypatch.setattr(V.registry, "snapshot", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(V.reason, "stats", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    s = V.view.snapshot(probes())
    assert s["modules"] == [] and s["registry_error"] == "RuntimeError" and s["reasoning"] == {"error": "RuntimeError"} and s["resources"]["tower"]["available"] and "tasks" in s
    json.dumps(s, default=str)


def test_every_probe_failing_still_returns(V):
    bad = lambda: (_ for _ in ()).throw(RuntimeError("x"))
    s = V.view.snapshot({"mac": bad, "scheduler": bad, "ollama": bad, "tower": bad})
    assert s["resources"]["local"]["available"] is False and s["resources"]["tower"]["available"] is False


def test_no_conversation_or_question_text_reaches_the_snapshot(V):
    V.tasks.register(V.tasks.Handler("k", lambda c: {"ok": True}, needs_model=False))
    tid = V.tasks.submit("k", "harmless title")["id"]
    V.tasks.register  # noqa: B018
    from evolve.orchestrator import workspace
    workspace.add(tid, "evidence", "SECRET-EVIDENCE-TEXT", confidence=0.7)
    with V.reason._conn() as c:
        c.execute("INSERT INTO orch_reason_log (t, qhash, pathway, providers, calls, ms, confidence, claim_class, triggers, verdict, independent, needs_review, cache_hit, degraded) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (time.time(), "hash123", "system2", "local-ollama", 3, 9000, 0.4, "inferred", '["SECRET-TRIGGER-WORD"]', "agree", 0, 1, 0, "[]"))
    blob = json.dumps(V.view.snapshot(probes()), default=str)
    assert "SECRET-EVIDENCE-TEXT" not in blob and "SECRET-TRIGGER-WORD" not in blob and "hash123" not in blob and "harmless title" in blob


def test_private_looking_task_titles_are_withheld(V):
    V.tasks.register(V.tasks.Handler("k", lambda c: {"ok": True}, needs_model=False))
    V.tasks.submit("k", "Call 555-555-0100 about the sheet")
    t = V.view.snapshot(probes())["tasks"]["recent"][0]
    assert "555" not in json.dumps(t) and "withheld" in t["title"]


def test_lists_are_capped(V):
    V.tasks.register(V.tasks.Handler("k", lambda c: {"ok": True}, needs_model=False))
    for i in range(25):
        V.tasks.submit("k", f"t{i}")
    assert len(V.view.snapshot(probes())["tasks"]["recent"]) == 10


def test_warnings_failing_health_degraded_and_high_findings_but_not_stale(V):
    V.health.beat("memory", "failing", None, "db locked")
    V.health.beat("graph", "ok")
    w = V.view.snapshot(probes(tower=False))["warnings"]
    texts = " | ".join(x["text"] for x in w)
    assert any(x["level"] == "error" and "health failing" in x["text"] for x in w) and "Tower offline" in texts
    # a module whose last report is old is shown on its card, never as a warning
    s = V.view.snapshot(probes())
    assert all("no health report" not in x["text"] for x in s["warnings"])


def test_failed_tasks_and_high_findings_warn(V):
    V.tasks.register(V.tasks.Handler("k", lambda c: {"ok": True}, needs_model=False))
    tid = V.tasks.submit("k", "x")["id"]
    V.tasks._finish(tid, "failed", error="E: x")
    with V.tasks._conn() as c:
        c.executescript("CREATE TABLE IF NOT EXISTS orch_feedback (id INTEGER PRIMARY KEY, first_seen REAL, last_seen REAL, kind TEXT, subject TEXT, severity TEXT, metric TEXT, detail TEXT, status TEXT DEFAULT 'open', proposal_id INTEGER, seen INTEGER DEFAULT 1, fingerprint TEXT UNIQUE)")
    from evolve.orchestrator import feedback
    with feedback._conn() as c:
        c.execute("INSERT INTO orch_feedback (first_seen, last_seen, kind, subject, severity, metric, detail, fingerprint) VALUES (?,?,?,?,?,?,?,?)", (1, 1, "failing_kind", "bad", "high", "{}", "bad tasks fail 60% of the time", "failing_kind:bad"))
    w = [x["text"] for x in V.view.snapshot(probes())["warnings"]]
    assert any("1 task(s) failed" in t for t in w) and any("fail 60%" in t for t in w)


# ---------- status hook ----------
def test_status_section_is_cached_but_suspension_warning_is_always_fresh(V, monkeypatch):
    calls = []
    monkeypatch.setattr(V.view, "snapshot", lambda probes=None: calls.append(1) or {"modules": [], "warnings": [{"level": "warn", "text": "w"}]})
    V.status._orch_cache.update(at=0.0, v=None)
    a = V.status._orchestrator(None, "enforcing: separate process")
    b = V.status._orchestrator({"reason": "tamper"}, "enforcing: separate process")
    assert len(calls) == 1 and a["warnings"] == [{"level": "warn", "text": "w"}]
    assert b["warnings"][0] == {"level": "error", "text": "Echo Evolve is suspended: tamper"}
    c = V.status._orchestrator(None, "supervisor NOT answering: Echo Evolve is closed (fail-closed)")
    assert c["warnings"][0]["level"] == "error" and "Security supervisor" in c["warnings"][0]["text"]


def test_status_build_survives_a_broken_orchestrator(V, monkeypatch):
    monkeypatch.setattr(V.view, "snapshot", lambda probes=None: (_ for _ in ()).throw(RuntimeError("boom")))
    V.status._orch_cache.update(at=0.0, v=None)
    o = V.status._orchestrator(None, "")
    assert o["error"] == "RuntimeError" and o["modules"] == []


# ---------- in-core scheduler ----------
def test_no_self_call_inside_the_core(V, monkeypatch):
    fake_sched = types.SimpleNamespace(SCHED=types.SimpleNamespace(snapshot=lambda: {"background": "waiting", "reason": "conversation", "running": [], "memory_free_percent": 55, "settings": {"min_free_percent": 10}, "manual_pause": None}))
    import core.sched
    monkeypatch.setitem(sys.modules, "core.server", types.ModuleType("core.server"))      # "we are inside the core"
    monkeypatch.setattr(core.sched, "SCHED", fake_sched.SCHED)                              # core.server uses this very object (from core.sched import SCHED)
    monkeypatch.setattr(V.resources, "_get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("HTTP self-call")))
    p = V.resources.p_scheduler()
    assert p["reachable"] and p["background"] == "waiting" and p["min_free_percent"] == 10


def test_outside_the_core_it_still_uses_http(V, monkeypatch):
    monkeypatch.delitem(sys.modules, "core.server", raising=False)
    monkeypatch.setattr(V.resources, "_get", lambda url, timeout=1.5: {"background": "allowed", "reason": None, "running": [], "memory_free_percent": 60, "settings": {}, "manual_pause": None})
    assert V.resources.p_scheduler()["background"] == "allowed"


# ---------- role table ----------
class P:
    def __init__(self, id, where, ok=True):
        self.id, self.where, self._ok = id, where, ok

    def configured(self):
        return (True, "") if self._ok else (False, "no key")


def test_role_table_reads_config_and_calls_no_model(V):
    provs = {"local-ollama": P("local-ollama", "local"), "claude": P("claude", "cloud"), "gpt": P("gpt", "cloud", ok=False)}
    off = V.reason.role_table({"providers": {"claude": {"enabled": False, "daily_calls": 30}}}, provs)
    ev = next(r for r in off if r["role"] == "evaluator")
    assert ev["provider"] == "local-ollama" and {"provider": "claude", "why": "not enabled in config"} in ev["unavailable"]
    on = V.reason.role_table({"providers": {"claude": {"enabled": True, "daily_calls": 30}}}, provs)
    assert next(r for r in on if r["role"] == "evaluator")["provider"] == "claude"
    assert next(r for r in on if r["role"] == "system1")["provider"] == "local-ollama"


def test_feedback_last_review_is_recorded(V):
    from evolve.orchestrator import feedback
    assert feedback.last_review() is None
    feedback.analyze(now=2_000_000_000)
    assert feedback.last_review()["t"] == 2_000_000_000


def test_view_is_read_only(V):
    src = (Path(__file__).resolve().parents[1] / "evolve" / "orchestrator" / "view.py").read_text()
    assert "run_probes" not in src and "set_state" not in src and "submit(" not in src and "tick(" not in src and "propose(" not in src and "INSERT" not in src


# ---------- plugin screen (lives in ~/newtricks; skipped if that checkout is absent) ----------
PLUGIN = Path.home() / "newtricks" / "plugins" / "echo-evolve"
needs_plugin = pytest.mark.skipif(not PLUGIN.is_dir(), reason="~/newtricks/plugins/echo-evolve not present")


@needs_plugin
def test_plugin_screens_never_build_html_from_data():
    for f in ("app.js", "orch.js"):
        src = (PLUGIN / "ui" / f).read_text()
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert bad not in src, f"{f} uses {bad}"


@needs_plugin
def test_plugin_manifest_is_valid_and_lists_the_orchestrator_screen():
    from core import plugins as P
    m = P.valid_manifest(json.loads((PLUGIN / "plugin.json").read_text()), "echo-evolve")
    assert m is not None
    assert "orch" in [i["screen"] for i in m["card"]["menu"]]
    assert "orch.js" in (PLUGIN / "ui" / "index.html").read_text() and "'orch'" in (PLUGIN / "ui" / "app.js").read_text()


@needs_plugin
def test_plugin_js_parses():
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    for f in ("app.js", "orch.js"):
        r = subprocess.run([node, "--check", str(PLUGIN / "ui" / f)], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, r.stderr[:300]


def test_orchestrator_section_stays_small(V):
    V.status._orch_cache.update(at=0.0, v=None)
    o = V.view.snapshot(probes())
    assert len(json.dumps(o, default=str)) < 40_000       # the whole status goes through the plugin runner on every screen refresh
