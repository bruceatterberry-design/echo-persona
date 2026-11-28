"""Phase 7: Evolve says what is ACTUALLY running: switch + evidence, never switch alone."""
import json
import sqlite3
import time

from evolve import truth

NOW = 1_800_000_000.0


def root(tmp_path, evolution, edim=None, turns=()):
    (tmp_path / "config").mkdir(); (tmp_path / "data").mkdir()
    (tmp_path / "config" / "evolution.json").write_text(json.dumps(evolution))
    (tmp_path / "config" / "edim.json").write_text(json.dumps(edim or {}))
    c = sqlite3.connect(tmp_path / "data" / "workspace.sqlite")
    c.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, started REAL, record TEXT)")
    for age_days, hints in turns:
        c.execute("INSERT INTO turns (started, record) VALUES (?,?)", (NOW - age_days * 86400, json.dumps({"hints": hints})))
    c.commit(); c.close()
    return tmp_path


def by(s):
    return {c["id"]: c for c in s["components"]}


def test_on_with_trace_is_executing_on_without_is_idle_off_is_off(tmp_path):
    r = root(tmp_path, {"variety": True, "honesty": True, "goals": False}, turns=[(1, ["variety"]), (2, ["variety", "style_note"]), (3, [])])
    c = by(truth.snapshot(r, NOW))
    assert c["variety"]["verdict"] == "executing" and c["variety"]["seen"] == 2 and "2 of 3" in c["variety"]["why"]
    assert c["honesty"]["verdict"] == "on_idle" and "not claimed as working" in c["honesty"]["why"]      # on, never seen acting: never reported as working
    assert c["goals"]["verdict"] == "off"


def test_old_traces_outside_the_window_do_not_count(tmp_path):
    r = root(tmp_path, {"variety": True}, turns=[(30, ["variety"]), (1, [])])
    assert by(truth.snapshot(r, NOW))["variety"]["verdict"] == "on_idle"


def test_cards_that_only_decided_nothing_are_not_acting(tmp_path):
    r = root(tmp_path, {"cards": "on"}, turns=[(1, ["card_none"]), (1, ["card_none"])])
    c = by(truth.snapshot(r, NOW))["cards"]
    assert c["verdict"] == "on_idle" and c["ran_only"] == 2 and "decided to do nothing" in c["why"]
    r2 = root(tmp_path / "b", {"cards": "on"}, turns=[(1, ["card_show"])]) if (tmp_path / "b").mkdir() is None else None
    assert by(truth.snapshot(r2, NOW))["cards"]["verdict"] == "executing"


def test_shadow_and_no_trace_features_are_labelled_as_such(tmp_path):
    r = root(tmp_path, {"cards": "shadow", "related": True}, edim={"feeling": "on"}, turns=[(1, ["card_show"])])
    c = by(truth.snapshot(r, NOW))
    assert c["cards"]["verdict"] == "shadow"                                  # a shadow card that "acted" is still only recorded
    assert c["related"]["verdict"] == "no_trace" and "cannot confirm" in c["related"]["why"]
    assert c["feeling"]["verdict"] == "no_trace"


def test_unreadable_traces_say_unknown_instead_of_guessing(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "evolution.json").write_text("{}")
    s = truth.snapshot(tmp_path, NOW)
    assert s["turns"] is None and all(c["verdict"] == "unknown" for c in s["components"])


def test_status_carries_the_truth_block(monkeypatch):
    from evolve import status
    monkeypatch.setattr(truth, "save_daily", lambda *a, **k: False)          # this test must not write a daily record into a real data folder
    s = status.build(tower={"online": False, "reason": "off", "capabilities": 0})
    assert "truth" in s and isinstance(s["truth"].get("components"), list)


def day(tmp_path, ago, switch, seen1, turns1, extra=None):
    """Write one daily record `ago` days back."""
    import time as _t
    folder = tmp_path / "data" / "evolve" / "truth"
    folder.mkdir(parents=True, exist_ok=True)
    at = NOW - ago * 86400
    comps = {c[0]: {"switch": False, "verdict": "off", "seen7": 0, "seen1": 0} for c in truth.COMPONENTS}
    comps["variety"] = {"switch": switch, "verdict": "executing" if seen1 else "on_idle", "seen7": seen1, "seen1": seen1}
    d = {"date": _t.strftime("%Y%m%d", _t.localtime(at)), "at": at, "turns7": 50, "turns1": turns1, "components": comps}
    (folder / (d["date"] + ".json")).write_text(json.dumps(d))


def test_daily_record_is_written_once_and_history_reads_back(tmp_path):
    r = root(tmp_path, {"variety": True}, turns=[(0.2, ["variety"]), (0.3, []), (3, ["variety"])])
    assert truth.save_daily(r, NOW) is True and truth.save_daily(r, NOW) is False
    h = truth.history(r)
    assert len(h) == 1 and h[0]["turns1"] == 2 and h[0]["components"]["variety"]["seen1"] == 1 and h[0]["components"]["variety"]["seen7"] == 2


def test_alert_when_a_feature_that_was_seen_goes_quiet_for_three_days(tmp_path):
    day(tmp_path, 10, True, 4, 30)
    for ago in (3, 2, 1):
        day(tmp_path, ago, True, 0, 20)
    a = truth.alerts(tmp_path, NOW)
    assert [i["id"] for i in a["items"] if i["kind"] == "trace_vanished"] == ["variety"] and "may be broken" in a["items"][0]["text"] and a["needs_history"] == 0


def test_no_alert_without_history_enough_turns_or_a_prior_sighting(tmp_path):
    day(tmp_path, 1, True, 0, 20)
    a = truth.alerts(tmp_path, NOW)
    assert a["items"] == [] and a["needs_history"] == 2                          # honest: too little history to say anything
    for ago in (4, 3, 2):
        day(tmp_path, ago, True, 0, 20)                                           # never seen at all: nothing "vanished"
    assert truth.alerts(tmp_path, NOW)["items"] == []
    day(tmp_path, 10, True, 4, 30)
    for ago in (3, 2, 1):
        day(tmp_path, ago, True, 0, 2)                                            # but the days were nearly silent: proves nothing
    assert [i for i in truth.alerts(tmp_path, NOW)["items"] if i["kind"] == "trace_vanished"] == []


def test_switch_change_between_records_is_reported(tmp_path):
    day(tmp_path, 2, True, 1, 20)
    day(tmp_path, 1, False, 0, 20)
    items = truth.alerts(tmp_path, NOW)["items"]
    assert items and items[0]["kind"] == "switch_changed" and "True to False" in items[0]["text"]


def test_modules_activity_from_the_audit_log(tmp_path):
    folder = tmp_path / "data" / "evolve"
    folder.mkdir(parents=True)
    (folder / "audit.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"t": NOW - 3600, "event": "orchestrator.task_done"}, {"t": NOW - 86400 * 20, "event": "dream.done"}, {"t": NOW - 60, "event": "orchestrator.task_done"}, {"t": NOW, "event": "mystery"}]))
    m = truth.modules_activity(tmp_path, NOW)
    assert m["orchestrator"]["events7"] == 2 and m["dream"]["events7"] == 0 and m["dream"]["last"] == NOW - 86400 * 20 and m["social"] == {"last": None, "events7": 0}
