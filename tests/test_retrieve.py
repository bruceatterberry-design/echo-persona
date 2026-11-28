"""Phase 3 (docs/MEMORY_ARCHITECTURE.md): retrieval engine v2 — who/what, when, words, meaning; quiet when nothing fits."""
import time
from datetime import datetime

import pytest

from memory import archive
from memory.entities import Entities
from memory.retrieve import Retriever, format_for_message, time_range
from memory.store import Memory, MemoryStore
from tests.test_entities import SEEDS

NOW = datetime(2026, 10, 31, 1, 0).timestamp()   # a Saturday


def day(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


@pytest.mark.parametrize("said,start,end", [
    ("What did we talk about yesterday?", "2026-10-30 00:00", "2026-10-31 00:00"),
    ("what did we talk about on Thursday", "2026-10-29 00:00", "2026-10-30 00:00"),
    ("the day before yesterday", "2026-10-29 00:00", "2026-10-30 00:00"),
    ("on October 27", "2026-10-27 00:00", "2026-10-28 00:00"),
    ("3 days ago", "2026-10-28 00:00", "2026-10-29 00:00"),
    ("last Christmas", "2025-12-25 00:00", "2025-12-26 00:00"),
    ("last Saturday", "2026-10-24 00:00", "2026-10-25 00:00"),
])
def test_time_words(said, start, end):
    a, b = time_range(said, NOW)
    assert (day(a), day(b)) == (start, end)


def test_no_time_words():
    assert time_range("What's my favorite food?", NOW) is None


@pytest.fixture
def world(tmp_path):
    s = MemoryStore(tmp_path / "m.sqlite")
    e = Entities(s, SEEDS)
    mems = {
        "wife": s.save(Memory(content="the loved one is my wife.")),
        "pie": s.save(Memory(content="the loved one's favorite food: she loves her mom's apple pie.", told_by="loved_one")),
        "cats": s.save(Memory(content="the owner has two cats, Milo and Daisy.")),
        "engine": s.save(Memory(content="the owner wants a rotary engine but can't afford it.")),
    }
    facts = {"wife": [("the owner", "married_to", "the loved one", "loved_one is my wife")],
             "pie": [("the loved one", "likes", "apple pie", "she loves her mom's apple pie")],
             "cats": [("the owner", "owns", "Milo", "two cats milo and daisy"), ("the owner", "owns", "Daisy", "two cats milo and daisy")],
             "engine": [("the owner", "wants", "a rotary engine", "owner wants a rotary engine")]}
    for k, m in mems.items():
        e.apply(m, {"entities": [{"name": "Milo", "type": "pet"}, {"name": "Daisy", "type": "pet"}],
                    "facts": [{"subject": a, "predicate": p, "object": o, "quote": q} for a, p, o, q in facts[k]]}, "t")
    return s, e, Retriever(s, e), mems


def test_my_means_the_speaker_and_facts_answer(world):
    s, e, r, mems = world
    res = r.retrieve("What's my favorite food?", speaker="loved_one", now=NOW)
    assert [h.memory.id for h in res.hits] == [mems["pie"].id]
    assert res.facts == {"the loved one": ["likes apple pie"]}             # only what was asked, for "my"
    assert "the loved one" not in r.retrieve("What's my favorite food?", speaker="owner", now=NOW).facts   # not given as the owner's


def test_rare_name_alone_is_enough_frequent_needs_a_topic(world):
    s, e, r, mems = world
    assert [h.memory.id for h in r.retrieve("Tell me about Milo.", now=NOW).hits] == [mems["cats"].id]
    for _ in range(5):                                                    # make the owner a frequent name
        e.db.execute("UPDATE entities SET mentions=mentions+10 WHERE name='the owner'")
    assert r.retrieve("When is the owner's birthday?", now=NOW).hits == []   # nothing about birthdays: quiet
    assert [h.memory.id for h in r.retrieve("What engine does the owner want?", now=NOW).hits] == [mems["engine"].id]


def test_facts_read_from_both_sides_and_asked_first(world):
    s, e, r, mems = world
    assert r.retrieve("Who is the loved one married to?", now=NOW).facts["the loved one"][0] == "married to the owner"
    assert r.facts_for(e.find("Milo")) == ["has the owner"] or "pet of the owner" in r.facts_for(e.find("Milo"))


def test_time_question_brings_that_days_notes(tmp_path):
    s = MemoryStore(tmp_path / "m.sqlite")
    thu = datetime(2026, 10, 29, 9, 0).timestamp()
    for i in range(16):
        s.add_turn("user", f"t{i}")
    s.db.execute("UPDATE turns SET ts=? + id*60", (thu,)); s.db.commit()
    archive.build_episodes(s, now=NOW)
    n = s.save(Memory(content="On Thursday we fixed some code.", kind="summary", status="inferred",
                      source="auto:conversation-summary", span="turns:1-16"))
    r = Retriever(s, Entities(s, SEEDS))
    res = r.retrieve("What did we talk about on Thursday?", now=NOW)
    assert [h.memory.id for h in res.hits] == [n.id] and res.hits[0].why == ["time"]
    assert "Oct 29" in format_for_message(res, s)                       # dated by the conversation, not the note
    assert r.retrieve("What did we talk about last Christmas?", now=NOW).hits == []


def test_hidden_and_excluded_left_out(world):
    s, e, r, mems = world
    s.forget(mems["pie"].id)
    assert r.retrieve("What's my favorite food?", speaker="loved_one", now=NOW).hits == []
    assert r.retrieve("Tell me about Milo.", now=NOW, exclude={mems["cats"].id}).hits == []


# ---- Evolution 1a': notes diet (what is written with the message; what was found stays the same) ----
def _result(s, contents, facts=None):
    from memory.retrieve import Hit, Result
    return Result(hits=[Hit(s.save(Memory(content=c)), 1.0 - i / 10, ["meaning"]) for i, c in enumerate(contents)],
                  entities=[], when=None, facts=facts or {})


def test_notes_diet_leaves_out_what_is_still_in_view(tmp_path):
    s = MemoryStore(tmp_path / "m.sqlite")
    res = _result(s, ["My first car was a green Dodge Dart.", "We drove to the lake in July.", "The shelf is in the hallway."],
                  {"the loved one": ["likes apple pie", "works at the school"]})
    full = format_for_message(res, s)
    assert all(x in full for x in ("green Dodge Dart", "the lake", "hallway", "likes apple pie; works at the school"))
    seen = "[From my notes. … My first car was a green Dodge Dart. (Nov 3) | the loved one: likes apple pie]\n\nI was thinking about my car."
    lean = format_for_message(res, s, seen=seen)
    assert "Dodge Dart" not in lean and "likes apple pie" not in lean          # already in view: not written again
    assert "the lake" in lean and "hallway" in lean and "the loved one: works at the school" in lean
    assert len(res.hits) == 3                                                         # what was found is untouched


def test_notes_diet_one_memory_for_a_statement_best_first(tmp_path):
    s = MemoryStore(tmp_path / "m.sqlite")
    res = _result(s, ["Best match.", "Second match.", "Third match."])
    one = format_for_message(res, s, max_hits=1)
    assert "Best match." in one and "Second match." not in one and "Third match." not in one
    assert "Second match." in format_for_message(res, s, seen="… Best match. (Nov 3)", max_hits=1)   # next best when the best is in view
    assert format_for_message(res, s, seen="Best match. Second match. Third match.", max_hits=1) == ""   # nothing new: no note at all


def test_notes_diet_is_off_unless_switched_on(tmp_path, monkeypatch):
    from core import server
    monkeypatch.setattr(server, "ROOT", tmp_path)
    monkeypatch.delenv("ECHO_NOTES_DIET", raising=False)
    assert server.evolution_switch("notes_diet") is False
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "evolution.json").write_text('{"notes_diet": true}')
    assert server.evolution_switch("notes_diet") is True
    monkeypatch.setenv("ECHO_NOTES_DIET", "off")
    assert server.evolution_switch("notes_diet") is False


def test_related_neighbour_is_added_only_when_switched_on(world, monkeypatch):
    """Phase 2: memory-to-memory 'related' links (memory/consolidate.py) add ONE neighbour when there is room and the switch is on."""
    s, e, r, mems = world
    a, b = mems["cats"], mems["pie"]                                   # two memories with no words in common
    s.db.execute("INSERT INTO relations(a_type,a_id,rel,b_type,b_id,weight,status,source,created) VALUES ('memory',?,'related','memory',?,0.9,'active','test',0)",
                 (a.id, b.id)); s.db.commit()
    q = "How many cats does the owner have, Milo and Daisy?"
    monkeypatch.setenv("ECHO_RELATED", "0")
    off = [h.memory.id for h in r.retrieve(q, now=NOW).hits]
    monkeypatch.setenv("ECHO_RELATED", "1")
    on = r.retrieve(q, now=NOW).hits
    assert b.id not in off and a.id in off
    assert b.id in [h.memory.id for h in on] and any(w.startswith("related") for h in on for w in h.why)
