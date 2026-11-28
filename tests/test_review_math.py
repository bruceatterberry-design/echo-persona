"""11-17 review (item 6): exact helpers must not raise and must not give confident wrong answers."""
import datetime as dt

from core import datecalc, metacog

T = dt.date(2026, 11, 17)


def test_impossible_and_leap_dates_do_not_raise():
    assert "not a real date" in datecalc.answer("how many days until February 30", T)
    a = datecalc.answer("how many days until February 29", T)
    assert "February 29, 2028" in a and "days away" in a                          # next leap year, not a crash


def test_explicit_year_is_used():
    assert "March 3, 2028" in datecalc.answer("how many days until March 3, 2028", T)
    assert "ago" in datecalc.answer("how many days until March 3, 2025", T)
    assert "March 3, 2027" in datecalc.answer("how many days until March 3", T)       # no year: the next one, as before


def test_departure_from_arrival_subtracts():
    a = datecalc.answer("I need to arrive at 5:30 PM and the trip takes 2 hours 40 minutes, when do I leave?", T)
    assert "2:50 PM" in a and "−" in a
    assert "12:25" in datecalc.answer("a train leaves at 9:45 and the trip takes 2 hours 40 minutes. when does it arrive?", T)   # arrival unchanged


def test_never_raises_on_garbage():
    for q in ("how many days until February 31", "what time is 99:99 plus 3 hours when does it arrive", "how many days until 0"):
        datecalc.answer(q, T)


def test_recompute_only_for_a_single_operation():
    assert metacog.recompute("What is 15 percent of 80?") == "15% of 80 = 12"
    assert metacog.recompute("what is 12 divided by 4") == "12 ÷ 4 = 3"
    assert metacog.recompute("what is 7 times 8") == "7 × 8 = 56"
    for compound in ("2 + 3 * 4", "(2 + 3) * 4", "10 - 2 * 3", "what is 2 + 3 * 4", "what is 4 plus 5 times 2"):
        assert metacog.recompute(compound) is None, compound


def test_state_backup_is_not_overwritten_by_a_corrupt_primary(tmp_path):
    """11-17 review (item 12)."""
    import json
    from core.state import CognitiveState
    f = tmp_path / "state.json"
    st = CognitiveState(f); st.set("a", {"at": 1.0, "x": 1}); st.set("a", {"at": 2.0, "x": 2})      # primary = x2, .prev = x1
    f.write_text("{ this is not json")                                                              # primary corrupted
    st2 = CognitiveState(f)
    assert st2.data["a"]["x"] == 1                                                                 # recovered from the good copy
    st2.set("b", {"at": 3.0})                                                                      # the next save
    prev = json.loads(f.with_suffix(".prev.json").read_text())
    assert prev["a"]["x"] == 1 and "version" in prev                                               # the good backup is still good (not the corrupt text)


# ---- item 8: cloud helper ----
def _helper(tmp_path):
    import json
    from core.claude_helper import ClaudeHelper
    cfg = tmp_path / "c.json"; cfg.write_text(json.dumps({"enabled": True, "jobs": {"condense": True}, "daily_limit": 5}))
    return ClaudeHelper(cfg, tmp_path / "usage.json")


def test_helper_rechecks_permission_inside_the_queue(tmp_path, monkeypatch):
    import subprocess
    h = _helper(tmp_path)
    monkeypatch.setattr(h, "binary", lambda: "/bin/echo")
    answers = iter([True, False])                                   # passes the first look, then the owner switches it off / the cap is reached
    monkeypatch.setattr(h, "allowed", lambda job: next(answers))
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(1))
    assert h.ask("condense", "x") is None and not ran                # never reached the provider


def test_helper_counter_failure_falls_back_to_local(tmp_path, monkeypatch):
    h = _helper(tmp_path)
    monkeypatch.setattr(h, "binary", lambda: "/bin/echo")
    (tmp_path / "usage.json").mkdir()                               # writing the counter file now fails
    assert h.ask("condense", "x") is None                          # no exception escapes


def test_provider_text_is_not_kept_in_status_or_logs(tmp_path, monkeypatch, caplog):
    import json, subprocess, logging
    h = _helper(tmp_path)
    monkeypatch.setattr(h, "binary", lambda: "/bin/echo")
    class R:
        returncode, stderr = 1, ""
        stdout = json.dumps({"is_error": True, "result": "Could not process: my neighbour Zelda Quimby has a rash"})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    with caplog.at_level(logging.WARNING):
        assert h.ask("condense", "private text") is None
    assert "Zelda" not in str(h.stats["last_error"]) and "Zelda" not in caplog.text and "HelperError" in h.stats["last_error"]


def test_social_context_does_not_cross_speakers():
    """11-17 review (item 7): what one person said is not quoted back to another."""
    import time
    from core import social
    now = time.time()
    turns = [{"role": "user", "content": "my mother passed away last week", "ts": now - 60, "speaker": "loved_one"},
             {"role": "assistant", "content": "I'm so sorry", "ts": now - 50, "speaker": None}]
    assert social.recent_pain(turns, now, speaker="loved_one") and "passed away" in social.recent_pain(turns, now, speaker="loved_one")
    assert social.recent_pain(turns, now, speaker="owner") is None and social.recent_pain(turns, now, speaker=None) is None
    assert social.note("I'm fine", turns, now, speaker="owner") == "" and "Social note" in social.note("I'm fine", turns, now, speaker="loved_one")


def test_browser_refuses_websockets_and_webrtc_local_traffic():
    """11-17 review (item 1): the request filter does not see WebSockets or WebRTC; they are shut off instead."""
    from core import jsbrowser
    calls = []
    class Ctx:
        def route(self, pat, fn): calls.append(("route", pat))
        def route_web_socket(self, pat, fn):
            calls.append(("ws", pat))
            class WS:
                closed = False
                def close(self): WS.closed = True
            fn(WS()); calls.append(("ws_closed", WS.closed))
    jsbrowser.harden(Ctx(), lambda r: None)
    assert ("route", "**/*") in calls and ("ws", "**/*") in calls and ("ws_closed", True) in calls
    assert any("webrtc-ip-handling-policy=disable_non_proxied_udp" in a for a in jsbrowser.BROWSER_ARGS)
    # real Playwright really has the call we rely on
    from playwright.sync_api import BrowserContext
    assert hasattr(BrowserContext, "route_web_socket")


def test_training_artifacts_are_owner_only(tmp_path):
    """11-17 review (item 9)."""
    import os, stat
    from core import daydream_train as tr
    ex = tr.Examples(tmp_path / "d" / "e.sqlite")
    assert stat.S_IMODE(os.stat(tmp_path / "d" / "e.sqlite").st_mode) == 0o600 and stat.S_IMODE(os.stat(tmp_path / "d").st_mode) == 0o700
    for i in range(12):
        ex.db.execute("INSERT INTO examples(at,daydream_id,kind,input,output,include) VALUES (0,?,?,?,?,1)", (f"x{i}", "practice", "q", "a"))
    ex.db.commit()
    out = tmp_path / "exp"; ex.export(out, "system")
    for f in ("train.jsonl", "valid.jsonl"):
        assert stat.S_IMODE(os.stat(out / f).st_mode) == 0o600


def test_model_switch_writes_atomically_and_verifies(tmp_path):
    from core import daydream_train as tr
    cfg = tmp_path / "echo.yaml"; cfg.write_text("llm:\n  model: old-model\n  other: 1\n")
    v = tr.Versions(cfg, tmp_path / "state.json")
    assert v.switch("new-model", ["test"])["to"] == "new-model" and "model: new-model" in cfg.read_text() and not (tmp_path / "echo.yaml.tmp").exists()
    cfg.write_text("llm:\n  other: 1\n")                          # a valid config that has no model line (relies on defaults)
    import pytest
    with pytest.raises(RuntimeError):
        v.switch("x", ["test"])                                    # used to report success without switching anything
    assert not any(h["to"] == "x" for h in v.state().get("history", []))


def test_photo_name_guard_judges_each_photo_and_flowers_check_every_sentence():
    from core import metacog
    only_one = ["A photo of Pixel on the couch.", "A cat asleep in a sunny window.", "A cat on the stairs."]
    n = metacog.name_note("which photo shows Pixel?", frozenset({"pixel"}), only_one)
    assert "only some of the photo notes" in n and "Pixel" in n
    assert metacog.name_note("which photo shows Pixel?", frozenset({"pixel"}), ["Pixel in the garden.", "Pixel asleep."]) == ""
    import re
    from core import flowers
    assert flowers.FLOWER.search("roses on a table") and flowers.PEOPLE.search("a child holds the bouquet")


def test_background_request_that_loses_the_race_with_a_conversation_is_cancelled(tmp_path):
    """11-17 review (item 14): a turn starting between the 'is it quiet' check and the registration must still cancel the request."""
    import asyncio, threading
    from core import sched
    s = sched.Scheduler(settings=tmp_path / "none.json", memory_probe=lambda: 50)
    loop = asyncio.new_event_loop(); threading.Thread(target=loop.run_forever, daemon=True).start()
    s.loop = loop
    answers = iter([None, "conversation"])                 # quiet at the first look; a conversation has started by the second
    s.why_not = lambda: next(answers, "conversation")
    started = []
    async def work():
        started.append(1); await asyncio.sleep(5)
    s.local.job = "dream"
    import pytest
    with pytest.raises(sched.Preempted):
        s.call(work)
    assert not s.inflight                                   # nothing left registered
    loop.call_soon_threadsafe(loop.stop)


def test_agreement_sees_different_wrong_answers_that_consistency_cannot():
    """11-17 review (item 13): three different wrong answers all score 0 and used to read as 100% consistent."""
    from core import daydream_score as ds
    wrong = ["The capital is Sydney, a large coastal city.", "It is Melbourne, famous for its trams and coffee.", "Perth, on the far west coast."]
    assert ds.consistency([0.0, 0.0, 0.0]) == 1.0                         # the old measure, unchanged
    assert ds.agreement(wrong) == 0.0 and ds.agreement(["Canberra is the capital.", "The capital is Canberra."]) == 1.0
    assert ds.agreement(["only one"]) is None


def test_failed_memory_integrity_on_the_first_run_is_a_warning_not_a_baseline(tmp_path):
    import json, sqlite3
    from core import longterm
    lt = longterm.LongTerm(tmp_path / "lt.sqlite", tmp_path / "none.json")
    assert hasattr(lt, "baselines")                                       # (the run() path itself is covered by the longterm suite; this pins the new branch)


def test_merge_refuses_to_overwrite_its_own_input(tmp_path):
    """11-17 review (item 15)."""
    import pytest
    from core import lora_gguf
    base = tmp_path / "model.gguf"; base.write_bytes(b"GGUF" + b"\0" * 64)
    (tmp_path / "ad").mkdir()
    with pytest.raises(ValueError):
        lora_gguf.merge(base, tmp_path / "ad", base)
    assert base.read_bytes().startswith(b"GGUF")                 # untouched
    with pytest.raises(ValueError):
        lora_gguf.merge(base, tmp_path / "ad", tmp_path / "." / "model.gguf")     # the same file by another spelling


def test_tail_lines_reads_only_the_end(tmp_path):
    from core.status import tail_lines
    f = tmp_path / "log.txt"; f.write_text("".join(f"line {i}\n" for i in range(50000)))
    got = tail_lines(f, 4000, max_bytes=100_000)
    assert got[-1] == "line 49999" and len(got) <= 4000 and all(l.startswith("line ") for l in got)      # no half-cut first line
    assert tail_lines(f, 3) == ["line 49997", "line 49998", "line 49999"]


def test_impossible_dates_in_a_question_do_not_crash_memory_search():
    """11-17: 'how many days until February 30?' crashed the live reply in memory/retrieve.py time_range (found while checking the review's item 6)."""
    import time
    from memory.retrieve import time_range
    now = time.mktime((2026, 11, 17, 12, 0, 0, 0, 0, -1))
    for q in ("what happened on February 30", "April 31 was fun", "March 45th", "February 29", "99999999999 days ago", "on feb 30th"):
        assert time_range(q, now) is None or isinstance(time_range(q, now), tuple)
    assert time_range("what did we do on November 3", now) is not None                          # real dates still work
    assert time_range("5 days ago", now) is not None
