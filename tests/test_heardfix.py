"""Misheard names are put right; ordinary words and unknown names are left alone."""
import sqlite3
import core.heardfix as hf


def db():
    d = sqlite3.connect(":memory:")
    d.execute("CREATE TABLE entities (id INTEGER PRIMARY KEY, name TEXT, type TEXT, mentions INT)")
    d.execute("CREATE TABLE aliases (entity_id INT, alias TEXT)")
    for i, (n, t, m) in enumerate([("Daisy", "pet", 9), ("Milo", "pet", 8), ("Riverside", "place", 5), ("the loved one", "person", 50), ("Casey", "person", 3), ("Echo", "self", 99)], 1):
        d.execute("INSERT INTO entities VALUES (?,?,?,?)", (i, n, t, m))
    hf._LEX.update(at=0.0, names={})
    return d


def test_fixes_near_miss_names():
    d = db()
    assert hf.fix_heard("Kosmo is on the couch.", d) == ("Milo is on the couch.", 1)
    assert hf.fix_heard("We drove to Fulten today.", d)[0] == "We drove to Riverside today."
    assert hf.fix_heard("Kosmo's bowl is empty.", d)[0] == "Milo's bowl is empty."


def test_leaves_real_words_known_names_and_strangers_alone():
    d = db()
    for t in ["Lunar eclipse tonight.", "The cosmos is big.", "Milo and Daisy played.", "Please call Tamara later.", "Casey said hello.", "Did Looner eat yet?", "Lara called.", "daisy is lowercase, not a name here."]:
        assert hf.fix_heard(t, d) == (t, 0), t


def test_no_word_list_means_no_changes(monkeypatch):
    monkeypatch.setattr(hf, "_WORDS", set())
    assert hf.fix_heard("Kosmo is here.", db()) == ("Kosmo is here.", 0)
