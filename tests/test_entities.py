"""Phase 2 (docs/MEMORY_ARCHITECTURE.md): entities and facts from memories, checked against the memory's own words."""
import time

import pytest

from memory import archive
from memory.entities import Entities
from memory.store import Memory, MemoryStore

SEEDS = {"self": "the owner", "echo": "Echo", "entities": [
    {"name": "the owner", "type": "person", "aliases": ["the owner", "the owner"]},
    {"name": "the loved one", "type": "person", "aliases": ["Laurie", "the owner's loved one"]},
    {"name": "Echo", "type": "self", "aliases": ["Echo"]}]}


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / "m.sqlite")


@pytest.fixture
def ents(store):
    return Entities(store, SEEDS)


def test_seeds_and_aliases(ents):
    assert ents.find("laurie") == ents.find("the loved one") == ents.find("LOVED_ONE .")
    assert ents.find("Echo") == ents.find("Echo") and ents.find("Tom") is None
    Entities(ents.store, SEEDS)                                          # seeding again changes nothing
    assert len(ents.list()) == 3


def test_only_facts_with_a_real_quote_and_known_predicate_are_kept(store, ents):
    m = store.save(Memory(content="the loved one is my wife. the loved one is a teacher. the owner has two cats, Milo and Daisy."))
    r = ents.apply(m, {"entities": [{"name": "Milo", "type": "pet"}, {"name": "Daisy", "type": "pet"}],
                       "facts": [
                           {"subject": "the loved one", "predicate": "married_to", "object": "the owner", "quote": "the loved one is my wife"},
                           {"subject": "the loved one", "predicate": "is_a", "object": "teacher", "quote": "the loved one is a teacher"},
                           {"subject": "Milo", "predicate": "pet_of", "object": "the owner", "quote": "two cats, Milo and Daisy"},
                           {"subject": "the loved one", "predicate": "likes", "object": "pizza", "quote": "the loved one loves pizza"},  # invented
                           {"subject": "the loved one", "predicate": "adores", "object": "the owner", "quote": "the loved one is my wife"},  # not on list
                           {"subject": "you", "predicate": "likes", "object": "cats", "quote": "two cats"},           # who?
                       ]}, "test")
    assert r["kept"] == 3 and r["dropped"] == {"quote": 1, "predicate": 1, "subject": 1, "object": 0, "hedge": 0}
    a = ents.about("Laurie")
    got = {(f["subject"], f["predicate"], f["object"]) for f in a["facts"]}
    assert got == {("the loved one", "married_to", "the owner"), ("the loved one", "is_a", "teacher")}
    assert all(f["status"] == "inferred" and f["confidence"] == 0.8 for f in a["facts"])   # from a confirmed memory
    owner = ents.about("the owner")
    assert {c["name"] for c in owner["connected"]} == {"the loved one", "Milo"}
    assert ents.entity(ents.find("Milo"))["type"] == "pet"
    assert [x["id"] for x in a["memories"]] == [m.id]


def test_note_facts_are_less_sure_and_lead_to_the_conversation(store, ents):
    for i in range(16):
        store.add_turn("user", f"t{i}", "loved_one")
    store.db.execute("UPDATE turns SET ts=ts-5000"); store.db.commit()
    archive.build_episodes(store)
    n = store.save(Memory(content="On Tuesday, the loved one shared that her middle name is Lee.", kind="summary",
                          status="inferred", confidence=0.6, source="auto:conversation-summary", span="turns:1-16"))
    assert "Echo" in ents.prompt_for(n) and "skip facts" in ents.prompt_for(n)
    ents.apply(n, {"facts": [{"subject": "the loved one", "predicate": "has_name", "object": "Lee",
                              "quote": "her middle name is Lee"}]}, "test")
    a = ents.about("the loved one")
    assert a["facts"][0]["confidence"] == 0.5 and a["facts"][0]["object"] == "Lee"
    assert len(a["episodes"]) == 1 and a["episodes"][0]["first_turn"] == 1


def test_edit_retires_old_facts_and_forget_hides_them(store, ents):
    m = store.save(Memory(content="the owner lives in Riverside, Ohio."))
    assert [x.id for x in ents.pending()] == [m.id]
    ents.apply(m, {"facts": [{"subject": "the owner", "predicate": "lives_in", "object": "Riverside, Ohio",
                              "quote": "lives in Riverside, Ohio"}]}, "test")
    assert ents.pending() == []
    time.sleep(0.01)
    store.correct(m.id, "the owner lives in Paducah, Ohio.")
    assert [x.id for x in ents.pending()] == [m.id]                      # edited → read again
    m2 = store.get(m.id)
    ents.apply(m2, {"facts": [{"subject": "the owner", "predicate": "lives_in", "object": "Paducah, Ohio",
                               "quote": "lives in Paducah, Ohio"}]}, "test")
    assert [f["object"] for f in ents.about("the owner")["facts"]] == ["Paducah, Ohio"]
    assert store.db.execute("SELECT COUNT(*) FROM facts WHERE retired IS NOT NULL").fetchone()[0] == 1   # kept
    store.forget(m.id)
    assert ents.about("the owner")["facts"] == [] and ents.about("the owner")["memories"] == []
    store.restore_hidden(m.id)
    assert len(ents.about("the owner")["facts"]) == 1


def test_unknown_name_returns_none_and_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from core.config import PersonaConfig
    from core.llm import EchoBackend
    from core.server import create_app
    import memory.entities as me
    monkeypatch.setattr(me, "load_seeds", lambda path=None: SEEDS)
    s = MemoryStore(tmp_path / "m.sqlite")
    c = TestClient(create_app(PersonaConfig(), EchoBackend(), s))
    assert c.get("/api/about", params={"name": "Laurie"}).json()["entity"]["name"] == "the loved one"
    assert c.get("/api/about", params={"name": "Nobody"}).status_code == 404
    assert {e["name"] for e in c.get("/api/entities").json()} == {"the owner", "the loved one", "Echo"}


def test_checks_for_the_models_usual_mistakes(store, ents):
    m = store.save(Memory(content="On Thursday I talked with the owner about a new memory system that will allow me to "
                                  "recognize voices. I can blink and smile. You mentioned a trip.", kind="summary",
                          status="inferred", source="auto:conversation-summary"))
    r = ents.apply(m, {"facts": [
        {"subject": "Echo", "predicate": "can", "object": "recognize voices", "quote": "will allow me to recognize voices"},
        {"subject": "Echo", "predicate": "can", "object": "blink and smile", "quote": "I can blink and smile"},
        {"subject": "the owner", "predicate": "has_name", "object": "the owner", "quote": "talked with the owner"},
        {"subject": "the loved one", "predicate": "talked_about", "object": "a trip", "quote": "You mentioned a trip"},  # who was "you"?
        {"subject": "Echo", "predicate": "talked_about", "object": "memory system", "quote": "a new memory system"},
    ]}, "test")
    assert r["kept"] == 2 and r["dropped"]["hedge"] == 1 and r["dropped"]["object"] == 1 and r["dropped"]["subject"] == 1
    assert {f["object"] for f in ents.about("Echo")["facts"]} == {"blink and smile", "memory system"}


def test_pet_facts_the_wrong_way_round_are_turned(store, ents):
    m = store.save(Memory(content="the owner has two cats, Milo and Daisy."))
    ents.apply(m, {"entities": [{"name": "Milo", "type": "pet"}],
                   "facts": [{"subject": "the owner", "predicate": "pet_of", "object": "Milo", "quote": "two cats milo and daisy"}]}, "t")
    assert [(f["subject"], f["predicate"], f["object"]) for f in ents.about("Milo")["facts"]] == [("Milo", "pet_of", "the owner")]


def test_pet_of_is_only_ever_true_for_an_animal(store, ents):
    """the owner, 2026-11-12: "the loved one pet_of the owner" must never be recorded; a person (or Echo) is never somebody's pet."""
    m = store.save(Memory(content="Milo holding the loved one with his paw, and the owner with his cats Milo and Daisy."))
    r = ents.apply(m, {"entities": [{"name": "Milo", "type": "pet"}], "facts": [
        {"subject": "the loved one", "predicate": "pet_of", "object": "the owner", "quote": "milo holding loved_one with his paw"},
        {"subject": "Echo", "predicate": "pet_of", "object": "the owner", "quote": "owner with his cats milo"},
        {"subject": "Milo", "predicate": "pet_of", "object": "the owner", "quote": "owner with his cats milo"}]}, "t")
    assert r["kept"] == 1 and r["dropped"]["subject"] == 2
    assert [(f["subject"], f["predicate"], f["object"]) for f in ents.about("the owner")["facts"] if f["predicate"] == "pet_of"] == [("Milo", "pet_of", "the owner")]
    assert not [f for f in ents.about("the loved one")["facts"] if f["predicate"] == "pet_of"]


def test_people_in_a_photo_are_not_echo_or_owner(store, ents):   # 2026-11-05: "Echo is_a woman"
    m = store.save(Memory(content='A photo in my "Our home" collection. What the photo shows: two smiling people, a man '
                          'with glasses on the left and a woman with long wavy hair and glasses on the right.',
                          source="photo:be311baefeea4bda"))
    r = ents.apply(m, {"entities": [], "facts": [
        {"subject": "Echo", "predicate": "is_a", "object": "woman", "quote": "a woman with long wavy hair and glasses"},
        {"subject": "the owner", "predicate": "is_a", "object": "man", "quote": "a man with glasses on the left"}]}, "test")
    assert r["kept"] == 0 and r["dropped"]["subject"] == 2
    m2 = store.save(Memory(content="the owner says: I'm the man with glasses in this photo.", source="photo:aaaaaaaaaaaaaaaa"))
    assert ents.apply(m2, {"entities": [], "facts": [
        {"subject": "the owner", "predicate": "is_a", "object": "man with glasses", "quote": "I'm the man with glasses"}]},
        "test")["kept"] == 1   # said in the first person: kept


def test_a_photo_that_names_owner_still_counts(store, ents):
    m = store.save(Memory(content="In this picture the owner is holding his daughter Anna.", source="photo:bbbbbbbbbbbbbbbb"))
    assert ents.apply(m, {"entities": [{"name": "Anna", "type": "person"}], "facts": [
        {"subject": "the owner", "predicate": "parent_of", "object": "Anna", "quote": "the owner is holding his daughter Anna"}]},
        "test")["kept"] == 1


def test_same_fact_kept_once_and_generic_photo_words_are_not_things(store, ents):
    """the owner, 2026-11-12: no exact duplicates from later memories, and no facts about 'the photo' / 'the setting' / 'a man'."""
    a = store.save(Memory(content="the owner likes egg drop soup."))
    b = store.save(Memory(content="the owner said he likes egg drop soup a lot."))
    for m in (a, b):
        ents.apply(m, {"facts": [{"subject": "the owner", "predicate": "likes", "object": "egg drop soup", "quote": "likes egg drop soup"}]}, "t")
    assert len([f for f in ents.about("the owner")["facts"] if f["predicate"] == "likes"]) == 1
    c = store.save(Memory(content="The photo shows the setting is a kitchen and a man cooks."))
    r = ents.apply(c, {"entities": [{"name": "the setting", "type": "thing"}], "facts": [
        {"subject": "the setting", "predicate": "is_a", "object": "a kitchen", "quote": "the setting is a kitchen"}]}, "t")
    assert r["kept"] == 0 and r["dropped"]["subject"] == 1
