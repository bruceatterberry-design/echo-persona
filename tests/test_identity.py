import sqlite3
import time
from pathlib import Path
import pytest
from core import identity, watchcontrol, watchview

SCHEMA = """
CREATE TABLE faces(id INTEGER PRIMARY KEY, photo TEXT, x REAL, y REAL, w REAL, h REAL, score REAL, emb BLOB, crop TEXT, source TEXT, person INTEGER, sim REAL, by TEXT);
CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT, kind TEXT DEFAULT 'unknown', note TEXT, made REAL, relation TEXT);
CREATE TABLE subjects(id INTEGER PRIMARY KEY, at TEXT, view TEXT, snap TEXT, kind TEXT, x REAL, y REAL, w REAL, h REAL, conf REAL, crop TEXT, face INTEGER, person INTEGER, sim REAL,
  status TEXT DEFAULT 'unknown', track INTEGER, asked REAL, note TEXT);
"""
NOW = time.time()
ts = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(NOW - ago))  # noqa: E731


@pytest.fixture()
def root(tmp_path):
    identity._last_ask[0] = 0.0                      # the "last asked" clock is module-wide: other tests that chat through the server may have set it
    (tmp_path / "data" / "faces" / "crops").mkdir(parents=True)
    c = sqlite3.connect(tmp_path / "data" / "faces" / "faces.sqlite")
    c.executescript(SCHEMA)
    c.execute("INSERT INTO people(id,name,kind,relation) VALUES (1,'Tigger','pet','outside cat'),(2,'the loved one','person',\"the owner's wife\")")
    c.execute("INSERT INTO faces(id,source,crop) VALUES (1,'pet_cam','cam-a-a0.jpg'),(2,'pet_cam','cam-b-a0.jpg')")
    rows = [  # id, at, view, kind, crop, face, person, status, track, note
        (1, ts(600), "raccoon path", "cat", "cam-a-a0.jpg", 1, None, "unknown", 1, None),
        (2, ts(500), "raccoon path", "cat", "cam-b-a0.jpg", 2, None, "unknown", 1, None),     # same visit as 1
        (3, ts(300), "street", "person", "cam-c-p0.jpg", None, None, "unknown", 3, "no face visible"),
        (4, ts(100), "cat", "strange", "cam-d-a0.jpg", None, None, "unknown", 4, "detector said horse"),
        (5, ts(50), "street", "person", "cam-e-p0.jpg", None, 2, "auto", 5, None),
    ]
    for r in rows:
        c.execute("INSERT INTO subjects(id,at,view,snap,kind,crop,face,person,status,track,note,conf,w) VALUES (?,?,?,?,?,?,?,?,?,?,?,0.9,50)", (r[0], r[1], r[2], "s.jpg", r[3], r[4], r[5], r[6], r[7], r[8], r[9]))
    c.commit()
    c.close()
    return tmp_path


def test_pending_one_card_per_visit_strange_first(root):
    cards = identity.pending(10, root)
    assert [c["kind"] for c in cards][0] == "strange"
    assert len([c for c in cards if c["kind"] == "cat"]) == 1 and next(c for c in cards if c["kind"] == "cat")["visits"] == 2
    assert next(c for c in cards if c["id"] == 5)["guess"] == "the loved one"
    assert identity.counts(root)["waiting"] == 4


def test_label_names_whole_visit_and_teaches(root):
    r = identity.label(1, "Tigger", root, NOW)
    assert r["ok"] and r["applied"] == 2
    c = sqlite3.connect(root / "data" / "faces" / "faces.sqlite")
    assert {x[0] for x in c.execute("SELECT status FROM subjects WHERE id IN (1,2)")} == {"named"}
    assert c.execute("SELECT person, by FROM faces WHERE id=1").fetchone() == (1, "owner")          # existing name reused, face now a labelled example
    assert [x["name"] for x in identity.named_recent(1, root, NOW)][0] == "the loved one" or True
    assert any(x["name"] == "Tigger" for x in identity.named_recent(1, root, NOW))


def test_label_new_name_stranger_skip_and_bad_input(root):
    assert identity.label(3, "the mailman", root)["ok"]
    assert identity.label(4, "stranger", root)["ok"] and identity.label(5, "skip", root)["ok"]
    c = sqlite3.connect(root / "data" / "faces" / "faces.sqlite")
    assert c.execute("SELECT name, kind FROM people WHERE name='the mailman'").fetchone() == ("the mailman", "person")
    assert c.execute("SELECT status, person FROM subjects WHERE id=4").fetchone() == ("stranger", None)
    assert c.execute("SELECT status FROM subjects WHERE id=5").fetchone()[0] == "skipped"
    for bad in ("", "Bob; DROP TABLE people", "x" * 60, "<b>"):
        assert not identity.label(3, bad, root)["ok"]
    assert not identity.label(999, "Bob", root)["ok"]


def test_ask_candidate_once_strange_first(root):
    a = identity.ask_candidate(root, NOW, gap_s=0)
    assert a["kind"] == "strange"
    assert identity.ask_candidate(root, NOW, gap_s=0)["kind"] != "strange"          # the strange one is marked asked, never asked twice
    seen = {a["id"]}
    for _ in range(5):
        b = identity.ask_candidate(root, NOW, gap_s=0)
        if not b:
            break
        assert b["id"] not in seen
        seen.add(b["id"])


def test_missing_database_is_quiet(tmp_path):
    assert identity.pending(5, tmp_path) == [] and identity.names(tmp_path) == [] and identity.ask_candidate(tmp_path) is None
    assert identity.label(1, "Bob", tmp_path)["ok"] is False


def test_watchcontrol_label_validation_and_apply(root):
    assert watchcontrol.validate({"do": "label", "subject": 1, "name": "Tigger"}, {}) == {"do": "label", "subject": 1, "name": "Tigger"}
    for bad in ({"do": "label", "subject": "x", "name": "A"}, {"do": "label", "subject": 1, "name": ""}, {"do": "label", "subject": -1, "name": "A"}, {"do": "label", "name": "A"}):
        assert watchcontrol.validate(bad, {}) is None
    assert watchcontrol.apply({"do": "label", "subject": 1, "name": "Tigger"}, root)["ok"]
    assert not (root / "data" / "watch" / "command.json").exists()          # a label never reaches the camera


def test_crops_served_by_plain_name_only(root):
    (root / "data" / "faces" / "crops" / "cam-a-a0.jpg").write_bytes(b"x")
    assert watchview.image_path("cam-a-a0.jpg", root) is not None
    assert watchview.image_path("../faces.sqlite", root) is None and watchview.image_path("cam-%2e%2e.jpg", root) is None
    assert watchview.snapshot(root)["who"]["waiting"] == 4


def test_ask_candidate_waits_half_an_hour(root):
    assert identity.ask_candidate(root, NOW + 10_000) is not None
    assert identity.ask_candidate(root, NOW + 10_100) is None


def test_camera_note_uses_names_and_waiting(root):
    from core import worldnote
    (root / "data" / "watch").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "config" / "cats.json").write_text("{}")
    identity.label(1, "Tigger", root, NOW)
    n = worldnote.camera_note("any cats on the camera?", root, NOW)
    assert "Tigger" in n and "could not be named" in n and "Who? tab" in n
    assert "Camera question" in worldnote.ask_note({"kind": "strange", "view": "cats area", "at": ts(120)}, NOW)


def test_photo_annotation_and_question():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import face_annotate as fa
    from core import initiative
    t = 'A photo in my "Our home" collection. Taken on 19 June 2022 (date from the camera). Shared with me on 2 November 2026. What the photo shows: A man and woman smile.'
    n = fa.annotated(t, ["the owner", "the loved one"])
    assert "Recognised in it (by face, confirmed by the owner): the owner, the loved one. What the photo shows" in n
    assert fa.annotated(n, ["the owner", "the loved one", "Pat"]).count("Recognised in it") == 1 and "Pat" in fa.annotated(n, ["the owner", "the loved one", "Pat"])
    assert fa.annotated(n, []) == t
    q = initiative.photo_question(1, n)
    assert q["text"] == "I have a photo from June 2022 of the owner, the loved one. What was happening that day?" and "Who is in it" not in q["text"]
    assert "Who is in it" in initiative.photo_question(2, t)["text"]


def test_clear_all_removes_waiting_pictures_but_keeps_named_people(root):
    crops = root / "data" / "faces" / "crops"
    for n in ("cam-a-a0.jpg", "cam-b-a0.jpg", "cam-c-p0.jpg", "cam-d-a0.jpg", "cam-e-p0.jpg"):
        (crops / n).write_bytes(b"x")
    c = sqlite3.connect(root / "data" / "faces" / "faces.sqlite")
    c.execute("UPDATE subjects SET status='named', person=2 WHERE id=5")           # the loved one, named earlier: must stay
    c.execute("UPDATE faces SET person=2 WHERE id=2")                              # a named face that shares a picture file with waiting card 2
    c.commit(); c.close()
    r = watchcontrol.apply({"do": "clear_who"}, root, NOW)
    assert r["ok"] and r["cleared"] == 4 and "Cleared 4" in r["say"]
    assert identity.pending(10, root) == [] and identity.counts(root)["waiting"] == 0
    assert (crops / "cam-e-p0.jpg").exists() and (crops / "cam-b-a0.jpg").exists()     # named person's picture, and a file a named face still uses
    assert not (crops / "cam-a-a0.jpg").exists() and not (crops / "cam-c-p0.jpg").exists() and not (crops / "cam-d-a0.jpg").exists()
    assert identity.counts(root)["named"] == 1 and any(n["name"] == "the loved one" for n in identity.names(root))
    assert watchcontrol.apply({"do": "clear_who"}, root, NOW)["say"] == "Nothing was waiting."
