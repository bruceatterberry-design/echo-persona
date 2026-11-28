"""Section 10 steps 1-2: lineage store, gate logging, reader, Awareness line. Isolated paths; no model, no network."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import daydream_train as T  # noqa: E402
from core import lineage as L  # noqa: E402


@pytest.fixture()
def P(tmp_path):
    return tmp_path / "state" / "lineage.jsonl"


def rec(P, verdict="kept", **kw):
    return L.record(P, adapter="echo-trained-20261117-0300", trained_on="42 corrections, 9 appreciations", verdict=verdict, why=["reasoning 0.5 → 0.6"],
                    deltas={"reasoning": {"old": 0.5, "new": 0.6}}, scorecard=None, **kw)


def test_record_appends_and_generation_survives_restart(P):
    assert L.generation(P) == 1
    assert rec(P)["generation"] == 1 and L.generation(P) == 2
    subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r}); from core import lineage as L; L.record({str(P)!r}, verdict='kept')"], check=True)
    assert L.generation(P) == 3                      # a fresh process continued the count
    assert len(P.read_text().splitlines()) == 2


def test_discarded_generation_is_recorded_with_why(P):
    r = L.record(P, adapter="a", verdict="discarded", why=["identity got worse: 0.900 → 0.800"], deltas={}, trained_on="x")
    got = L.tree(1, P)[0]
    assert got["verdict"] == "discarded" and got["why"] == ["identity got worse: 0.900 → 0.800"] and got["generation"] == r["generation"]


def test_bad_verdict_refused(P):
    with pytest.raises(ValueError):
        L.record(P, verdict="maybe")


def test_tree_returns_last_n_newest_last(P):
    for i in range(5):
        rec(P)
    assert [r["generation"] for r in L.tree(3, P)] == [3, 4, 5] and L.tree(0, P) == []


def test_stats_survival_matches(P):
    assert L.stats(P)["survival_rate"] is None
    for v in ("kept", "discarded", "discarded", "kept"):
        rec(P, v)
    s = L.stats(P)
    assert (s["generations"], s["kept"], s["discarded"], s["survival_rate"]) == (4, 2, 2, 0.5) and s["best_reasoning_delta"] == 0.1


def test_works_from_a_fresh_process(P):
    rec(P)
    out = subprocess.run([sys.executable, "-c", f"import sys, json; sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r}); from core import lineage as L; print(json.dumps([L.stats({str(P)!r}), L.tree(5, {str(P)!r})]))"],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out)[0]["generations"] == 1


def test_no_secrets_prompts_or_paths_in_the_log(P):
    L.record(P, adapter="/Users/x/data/adapters/echo-trained-1", verdict="kept", trained_on="n", why=["key sk-abcdefghijklmnopqrstuvwxyz0123 leaked", "x" * 1000],
             deltas={"reasoning": {"old": 1, "new": 2}}, scorecard=None, prompt="SECRET PROMPT TEXT", weights=[1, 2, 3], api_key="abc")
    text = P.read_text()
    assert "SECRET PROMPT" not in text and "sk-abc" not in text and "/Users/" not in text and "weights" not in text and "api_key" not in text
    r = json.loads(text)
    assert r["adapter"] == "echo-trained-1" and len(r["why"][1]) <= 300


def test_torn_line_does_not_hide_the_tree(P):
    rec(P)
    with open(P, "a") as f:
        f.write('{"generation": 2, "verd\n')
    rec(P)
    assert len(L.tree(10, P)) == 2


def test_summary_line_honest(P):
    assert "first" in L.summary_line(P)
    rec(P)
    rec(P, "discarded")
    line = L.summary_line(P)
    assert "generation 3 next" in line and "discarded" in line and "1 of 2 kept (50%)" in line


def test_gate_unchanged():
    ok, why = T.gate({"reasoning": .5, "daydream_set": .5, "identity": .9, "invention": .1, "personality": .8},
                     {"reasoning": .6, "daydream_set": .5, "identity": .9, "invention": .1, "personality": .8})
    assert ok and why == ["reasoning 0.500 → 0.600"]
    ok, why = T.gate({"reasoning": .5, "daydream_set": .5, "identity": .9, "invention": .1, "personality": .8},
                     {"reasoning": .6, "daydream_set": .5, "identity": .8, "invention": .1, "personality": .8})
    assert not ok and any("identity got worse" in w for w in why)


def test_deltas_helper():
    assert L.deltas({"reasoning": .5}, {"reasoning": .6, "identity": 1}, ("reasoning", "identity")) == {"reasoning": {"old": .5, "new": .6}, "identity": {"old": None, "new": 1}}


def test_training_script_logs_every_gate_decision_after_deciding():
    src = (Path(__file__).resolve().parents[1] / "scripts" / "daydream_train.py").read_text()
    i, j, k = src.index("ok, why = T.gate(cur, cand)"), src.index("lineage.record("), src.index("if ok:\n            versions.switch")
    assert i < j < k and 'verdict="kept" if ok else "discarded"' in src       # after the decision is made, before it is acted on, for both outcomes
    assert "except Exception" in src[j:k]                                    # a lineage failure can never break training


def test_awareness_report_has_the_lineage_line(tmp_path, monkeypatch):
    from core import edim_link
    monkeypatch.setattr(L, "PATH", tmp_path / "l.jsonl")
    class C:        # noqa: E301
        def __getattr__(self, n): return lambda *a, **k: None
    link = edim_link.EdimLink(C(), edim="off", awareness="off", feeling="off")
    assert link.report()["lineage"].startswith("Lineage:")


# ---- step 3 helpers ----
from datetime import datetime  # noqa: E402


def chi(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=L.TZ).timestamp()


def test_window_matches_the_bridge_source_of_truth():
    from dream_bridge.bridge import service
    assert tuple(service.DREAM_WINDOW) == L.WINDOW_FALLBACK


def test_due_is_window_close_of_the_day_queued():
    assert L.window_close(chi(2026, 11, 17, 9, 30)) == chi(2026, 11, 17, 22)
    assert L.window_close(chi(2026, 11, 17, 18, 5)) == chi(2026, 11, 17, 22)
    assert L.window_close(chi(2026, 11, 17, 23, 0)) == chi(2026, 11, 18, 22)      # after the close: the next one, not instant death
    assert L.window_close(chi(2026, 11, 17, 22, 0)) == chi(2026, 11, 18, 22)


def test_due_survives_a_daylight_saving_change():
    assert L.window_close(chi(2026, 11, 1, 12)) == chi(2026, 11, 1, 22)           # DST ended 2026-11-01 in Chicago


def test_urgency_rises_to_one_and_stays_in_range():
    due = chi(2026, 11, 17, 22)
    vals = [L.urgency(due, chi(2026, 11, 17, h)) for h in (9, 18, 20, 21, 22, 23)]
    assert vals == [0.0, 0.0, 0.5, 0.75, 1.0, 1.0] and vals == sorted(vals)


def test_expired_items_are_split_not_dropped_silently(P):
    now = chi(2026, 11, 17, 22, 1)
    items = [{"id": 1, "due": chi(2026, 11, 17, 22)}, {"id": 2, "due": chi(2026, 11, 18, 22)}, {"id": 3}]
    alive, dead = L.split_expired(items, now)
    assert [i["id"] for i in alive] == [2, 3] and [i["id"] for i in dead] == [1]
    ev = L.log_expiry(len(dead), "1 question about tides", P)
    assert ev["event"] == "expired" and L.expired_events(5, P)[0]["count"] == 1


def test_expiry_events_do_not_count_as_generations(P):
    rec(P)
    L.log_expiry(3, "3 items", P)
    assert L.generation(P) == 2 and len(L.tree(10, P)) == 1 and L.stats(P)["generations"] == 1
    rec(P)
    assert L.tree(10, P)[-1]["generation"] == 2


def test_window_is_read_from_the_bridge_file_without_importing_it():
    assert L.window() == (18, 22) and "dream_bridge" not in "".join(l for l in Path(L.__file__).read_text().splitlines() if l.startswith(("import", "from")))


def test_item_due_exactly_now_is_expired():
    alive, dead = L.split_expired([{"id": 1, "due": 100.0}], now=100.0)
    assert dead and not alive


def test_master_prompt_has_the_lineage_section_and_no_secrets():
    doc = (Path(__file__).resolve().parents[1] / "docs" / "ECHO_MASTER_PROMPT.md").read_text()
    sec = doc[doc.index("## 9. Your lineage"):]
    assert "discarded generation is still a generation" in sec and "22:00" in sec and "never silent" in sec
    assert not L.SECRETISH.search(sec.replace("`state/lineage.jsonl`", "")) and doc.index("## 8. Settings") < doc.index("## 9. Your lineage")
    assert (18, 22) == L.window()                                  # the number the section states is the real window
