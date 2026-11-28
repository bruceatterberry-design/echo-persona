"""Directive Stage 3 step 3.2: derived ownership and visibility. Synthetic memory database; read-only; nothing is written."""
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def O(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import ownership
    db = sqlite3.connect(tmp_path / "m.sqlite")
    db.row_factory = sqlite3.Row
    db.executescript("CREATE TABLE memories (id INTEGER PRIMARY KEY, kind TEXT, status TEXT, told_by TEXT, people TEXT, source TEXT, content TEXT, span TEXT, hidden INTEGER DEFAULT 0);"
                     "CREATE TABLE turns (id INTEGER PRIMARY KEY, role TEXT, content TEXT, ts REAL, speaker TEXT, sent INTEGER);")
    return type("O", (), dict(own=ownership, db=db, tmp=tmp_path))


def mem(O, **kw):
    d = {"id": 1, "kind": "memory", "status": "confirmed", "told_by": None, "people": "", "source": "", "content": "A plain note", "span": None, **kw}
    return d


def test_unknown_is_the_default_and_means_nobody(O):
    c = O.own.classify_memory(mem(O, source="learned:3"))
    assert c["owner"] == "unknown" and c["audience"] == [] and "no rule recognises" in c["reasons"][0]
    assert O.own.classify_memory(mem(O, source="somewhere:new"))["owner"] == "unknown"


def test_school_work_is_loved_one_only_and_beats_everything(O):
    for kw in ({"told_by": "owner", "source": "owner:recording:x"}, {"source": "auto:conversation-summary"}, {"source": "evolve:unverified:1"}):
        c = O.own.classify_memory(mem(O, content="Notes about the loved one's students and the IEP goals", **kw))
        assert c["owner"] == "loved_one" and c["audience"] == ["loved_one"] and "school work" in c["reasons"][0]


def test_owner_sources(O):
    for kw in ({"told_by": "owner"}, {"source": "owner:correction"}, {"source": "owner:personality-review"}, {"source": "owner:panel"}, {"told_by": None, "source": "owner:chat"}):
        assert O.own.classify_memory(mem(O, **kw))["owner"] == "owner"
    c = O.own.classify_memory(mem(O, source="evolve:unverified:7"))
    assert c["owner"] == "owner" and "PIN" in c["reasons"][0]


def test_a_owner_memory_that_mentions_loved_one_stays_owners_and_is_flagged(O):
    c = O.own.classify_memory(mem(O, told_by="owner", content="the loved one and I went to the lake", people="the owner, the loved one"))
    assert c["owner"] == "owner" and c["mentions_loved_one"] and "mentions the loved one" in c["reasons"][0] and c["audience"] == ["owner"]
    assert not O.own.classify_memory(mem(O, told_by="owner", content="I fixed the fence"))["mentions_loved_one"]


def test_told_by_loved_one(O):
    c = O.own.classify_memory(mem(O, told_by="loved_one", content="I like tulips"))
    assert c["owner"] == "loved_one" and c["audience"] == ["loved_one"]
    assert O.own.classify_memory(mem(O, source="loved_one:panel"))["owner"] == "loved_one"


@pytest.mark.parametrize("speakers,expect", [({"owner"}, "owner"), ({"loved_one"}, "loved_one"), ({"owner", "loved_one"}, "shared"), ({"unknown"}, "unknown"),
                                             ({"owner", "unknown"}, "unknown"), ({"owner", "loved_one", "unknown"}, "unknown"), (set(), "unknown"), (None, "unknown")])
def test_summaries_take_their_owner_from_who_spoke(O, speakers, expect):
    assert O.own.classify_memory(mem(O, source="auto:conversation-summary", status="inferred"), speakers)["owner"] == expect


def test_speakers_are_read_from_the_turns_of_the_span(O):
    rows = [(1, "user", "hi", 0, "owner"), (2, "assistant", "hello", 0, None), (3, "user", "yes", 0, None), (4, "user", "ok", 0, "loved_one"), (5, "user", "later", 0, "owner")]
    O.db.executemany("INSERT INTO turns (id, role, content, ts, speaker) VALUES (?,?,?,?,?)", rows)
    assert O.own.speakers_of_span(O.db, "turns:1-2") == {"owner"}                    # the assistant never counts
    assert O.own.speakers_of_span(O.db, "turns:1-3") == {"owner", "unknown"}         # an unrecorded speaker is 'unknown', never assumed to be the owner
    assert O.own.speakers_of_span(O.db, "turns:4-5") == {"loved_one", "owner"}
    assert O.own.speakers_of_span(O.db, None) is None and O.own.speakers_of_span(O.db, "garbage") is None


def test_visibility_matrix(O):
    cls = lambda o: {"id": 9, "owner": o, "audience": list(O.own.AUDIENCE[o])}
    can = lambda o, v, rules=(): O.own.visible(cls(o), v, rules)[0]
    assert can("owner", "owner") and not can("owner", "loved_one") and not can("owner", None)
    assert can("loved_one", "loved_one") and not can("loved_one", "owner") and not can("loved_one", None)
    assert can("shared", "owner") and can("shared", "loved_one") and can("shared", None)
    assert can("echo", "owner") and can("echo", "loved_one") and can("echo", None)
    assert not any(can("unknown", v) for v in ("owner", "loved_one", None))
    ok, why = O.own.visible(cls("loved_one"), "owner")
    assert not ok and "owned by loved_one" in why and "sharing rule" in why


def test_an_approved_sharing_rule_opens_exactly_what_it_names(O):
    unk = {"id": 5, "owner": "unknown", "audience": []}
    rule = [{"scope": "memory", "id": 5, "to": "owner"}]
    assert O.own.visible(unk, "owner", rule)[0] and not O.own.visible(unk, "loved_one", rule)[0] and not O.own.visible(unk, None, rule)[0]
    assert not O.own.visible({"id": 6, "owner": "unknown", "audience": []}, "owner", rule)[0]            # a rule for #5 does not open #6
    both = [{"scope": "memory", "id": 5, "to": "both"}]
    assert O.own.visible(unk, "loved_one", both)[0] and O.own.visible(unk, None, both)[0]
    loved_one = {"id": 7, "owner": "loved_one", "audience": ["loved_one"]}
    assert O.own.visible(loved_one, "owner", [{"scope": "memory", "id": 7, "to": "owner"}])[0]                # the loved one's item can reach the owner ONLY through an explicit rule


def test_classify_all_and_report_are_read_only_and_skip_hidden(O):
    O.db.executemany("INSERT INTO memories (id, kind, status, told_by, people, source, content, span, hidden) VALUES (?,?,?,?,?,?,?,?,?)", [
        (1, "memory", "confirmed", "owner", "", "owner:recording:a", "I like fishing", None, 0),
        (2, "summary", "inferred", None, "", "auto:conversation-summary", "A chat", "turns:1-2", 0),
        (3, "memory", "confirmed", "owner", "", "owner:x", "hidden one", None, 1),
        (4, "knowledge", "learned", None, "", "learned:2", "A poem", None, 0),
        (5, "summary", "inferred", None, "", "auto:conversation-summary", "IEP goals for her students", "turns:1-2", 0)])
    O.db.executemany("INSERT INTO turns (id, role, content, ts, speaker) VALUES (?,?,?,?,?)", [(1, "user", "hi", 0, "owner"), (2, "user", "yo", 0, "loved_one")])
    O.db.commit()
    before = O.db.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    r = O.own.report(O.db)
    assert r["memories"] == 4 and r["by_owner"] == {"owner": 1, "loved_one": 1, "shared": 1, "echo": 0, "unknown": 1} and r["restricted_to_nobody"] == 1
    assert O.db.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == before


def test_never_writes_anywhere():
    src = (Path(__file__).resolve().parents[1] / "evolve" / "ownership.py").read_text()
    for bad in ("INSERT", "UPDATE", "DELETE", "write_text", "open(", "commit"):
        assert bad not in src, bad


REAL = Path(__file__).resolve().parents[1] / "data" / "memory.sqlite"


@pytest.mark.skipif(not REAL.is_file(), reason="no memory database here")
def test_real_memory_smoke_if_present(O):
    db = O.own.ro.open_ro(REAL)                         # explicit path, read-only (mode=ro)
    try:
        r = O.own.report(db)
        rows = O.own.classify_all(db)
    finally:
        db.close()
    assert r["memories"] > 100 and sum(r["by_owner"].values()) == r["memories"] == len(rows)
    for c in rows:
        if c["owner"] == "loved_one":
            assert c["audience"] == ["loved_one"]
        if c["owner"] == "unknown":
            assert c["audience"] == []
    assert r["by_owner"]["loved_one"] >= 1                   # the school-work items are found and kept for the loved one


def test_classify_id_reads_one_memory_and_fails_closed(O):
    O.db.executemany("INSERT INTO memories (id, kind, status, told_by, people, source, content, span, hidden) VALUES (?,?,?,?,?,?,?,?,?)", [
        (1, "memory", "confirmed", "owner", "", "owner:chat", "I like fishing", None, 0),
        (2, "memory", "confirmed", "owner", "", "owner:chat", "forgotten", None, 1),
        (3, "summary", "inferred", None, "", "auto:conversation-summary", "IEP goals for her students", "turns:1-1", 0)])
    O.db.execute("INSERT INTO turns (id, role, content, ts, speaker) VALUES (1,'user','x',0,'loved_one')")
    O.db.commit()
    c = O.own.classify_id("memory:1", O.db)
    assert c["owner"] == "owner" and c["id"] == "memory:1"
    assert O.own.classify_id(1, O.db)["owner"] == "owner" and O.own.classify_id("1", O.db)["owner"] == "owner"
    assert O.own.classify_id(3, O.db)["owner"] == "loved_one"
    for bad in (2, 99, "abc", None):                       # forgotten, missing, malformed: unknown, visible to nobody
        d = O.own.classify_id(bad, O.db)
        assert d["owner"] == "unknown" and d["audience"] == []


def _rule(O, on=True):
    d = O.tmp / "data" / "evolve"
    d.mkdir(parents=True, exist_ok=True)
    (d / "ownership_rules.json").write_text('{"unidentified_without_loved_one_is_owner": %s}' % ("true" if on else "false"))


def _summary(O, text, sp):
    return O.own.classify_memory(mem(O, source="auto:conversation-summary", content=text), sp)


def test_unidentified_rule_is_off_by_default_and_when_false(O):
    assert _summary(O, "On Tuesday I talked about the weather.", {"unknown"})["owner"] == "unknown"
    _rule(O, False)
    assert _summary(O, "On Tuesday I talked about the weather.", {"unknown", "owner"})["owner"] == "unknown"


def test_unidentified_without_any_sign_of_loved_one_is_owners_when_on(O):
    _rule(O)
    for sp in ({"unknown"}, {"owner", "unknown"}):
        c = _summary(O, "On Tuesday we talked about the weather and a poem.", sp)
        assert c["owner"] == "owner" and c["audience"] == ["owner"] and "approved 2026-11-18" in c["reasons"][0]


def test_unidentified_rule_keeps_anything_pointing_to_loved_one_unknown(O):
    _rule(O)
    for text in ("On Tuesday I talked with the loved one about feeling tired.", "She mentioned wanting to watch cat videos.", "He asked about his wife's day.", "Her friend called."):
        assert _summary(O, text, {"unknown"})["owner"] == "unknown", text
    assert _summary(O, "A quiet chat about weather.", {"owner", "loved_one", "unknown"})["owner"] == "unknown"      # the loved one was identified: never narrowed
    assert O.own.classify_memory(mem(O, source="auto:conversation-summary", content="the loved one's students and their IEP goals"), {"unknown"})["owner"] == "loved_one"   # her private work stays hers


def test_unidentified_rule_never_touches_other_sources_and_survives_bad_file(O):
    _rule(O)
    assert O.own.classify_memory(mem(O, source="somewhere:new", content="weather"), None)["owner"] == "unknown"
    (O.tmp / "data" / "evolve" / "ownership_rules.json").write_text("{not json")
    assert _summary(O, "weather chat", {"unknown"})["owner"] == "unknown"
