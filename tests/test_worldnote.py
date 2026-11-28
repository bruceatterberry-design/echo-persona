import json, time
from pathlib import Path
from core import answers as a
from core import worldnote as w

CATS = {"indoor": [{"name": "Milo"}, {"name": "Daisy"}],
        "cats": [{"name": "Tigger", "look": "light colored; often on the mat", "keywords": ["orange"]},
                 {"name": "Pepper", "look": "grey tabby with a white chest", "keywords": ["gray", "grey", "tabby"]}]}


def root(tmp_path, animals=(), events=()):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "cats.json").write_text(json.dumps(CATS))
    (tmp_path / "data" / "watch").mkdir(parents=True)
    (tmp_path / "data" / "watch" / "animals.jsonl").write_text("\n".join(json.dumps(a) for a in animals))
    (tmp_path / "data" / "watch" / "events.jsonl").write_text("\n".join(json.dumps(a) for a in events))
    return tmp_path


def test_system_block_separates_inside_and_outside(tmp_path):
    t = w.system_block(root(tmp_path))
    assert "Milo and Daisy live INSIDE" in t and "OUTSIDE cats are Tigger" in t and "Pepper" in t
    assert "never means the inside ones" in t


def test_system_block_covers_self_body_time_camera(tmp_path):
    t = w.system_block(root(tmp_path))
    for must in ("I am Echo", "HE is making it", "I have no body", "Time passes even when", "can't watch a camera continuously"):
        assert must in t
    assert "worry" in t            # said gently
    assert t == w.system_block(tmp_path)   # steady text: same every time (prompt cache)


def test_system_block_survives_missing_cats_file(tmp_path):
    assert "Who is who" in w.system_block(tmp_path) and "The cats" not in w.system_block(tmp_path)


def test_clock_note_only_when_it_matters():
    now = 1_800_000_000.0
    assert w.clock_note("okay", now - 30, now) is None
    n = w.clock_note("okay", now - 720, now)
    assert n and "12 minutes" in n and n.startswith("[Clock:")
    assert w.clock_note("how long was I gone?", now - 30, now).startswith("[Clock: it's")
    assert "hour" in w.clock_note("good morning", now - 7 * 3600, now)
    assert w.clock_note("okay", None, now) is None


def test_camera_note_wanted():
    assert w.wants_camera("look at the security cameras and spot the cats")
    assert w.wants_camera("any of the outside cats out there?") and w.wants_camera("is Tigger around")
    assert not w.wants_camera("Daisy is sleeping on the couch") and not w.wants_camera("I'm making coffee")


def test_plain_cat_questions_reach_the_camera_not_the_web(tmp_path):
    """2026-11-24 (the owner): "show me the cats" / "how are the cats" / "where are the cats" fell through every
    pattern (none needs a bare "the/my/our cats") and got answered as cat trivia from the web instead of the
    camera. Generic trivia about cats as a species (no "the"/"my"/"our") must still go through as before."""
    for text in ("Show me the cats", "How are the cats", "Where are the cats", "What are the cats doing",
                 "What do the cats look like", "Tell me about the cats", "I want to see the cats"):
        assert w.wants_camera(text), text
        assert not (a.is_general(text) and not w.wants_camera(text)), text   # the combined server.py gate: never web-searched
    for text in ("Are cats nocturnal", "What is the lifespan of a cat", "Why do cats purr"):
        assert not w.wants_camera(text), text   # a cat question with no "the/my/our": still ordinary trivia


def test_the_cats_also_gets_a_live_look_not_just_the_log():
    for text in ("Show me the cats", "Where are the cats", "How are the cats", "What are the cats doing"):
        assert w.wants_live_look(text), text


def test_camera_note_reports_log_and_honesty(tmp_path):
    now = time.time()
    at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - 1500))
    r = root(tmp_path, animals=[{"at": at, "view": "raccoon_path", "kind": "cat", "color": "gray tabby"}],
             events=[{"start": at, "seen": [{"what": "person"}]}])
    n = w.camera_note("can you check the camera for the cats?", r, now)
    assert "recorded earlier" in n and "25 minutes ago" in n and "Pepper" in n and "1 person" in n and n.endswith("]")
    assert "Milo, Daisy) are never" in n


def test_camera_note_nothing_logged_and_off_topic(tmp_path):
    r = root(tmp_path)
    assert "no cat was logged" in w.camera_note("look at the camera", r)
    assert w.camera_note("how was your night", r) is None


def test_camera_follow_up_keeps_topic(tmp_path):
    r = root(tmp_path)
    assert w.camera_note("go ahead and look by yourself", r, recent=("check the security cameras",)) is not None
    assert w.camera_note("go ahead and look by yourself", r, recent=("how was your day",)) is None
    assert w.camera_note("I made coffee and it was lovely today", r, recent=("check the security cameras",)) is None


def test_never_keep_an_eye(tmp_path):
    assert '"keep an eye on"' in w.system_block(root(tmp_path))


def test_date_and_day_questions_get_the_clock():
    """Training session 2026-11-24: 'What is today's date?' got no clock note, so Echo said he had no access to the date."""
    from core import worldnote
    for q in ("What is today's date?", "What's the date today?", "What day is it?", "What is the date?", "Do you know today's date"):
        assert worldnote.clock_note(q, None), q
    assert worldnote.clock_note("I like the dates in this fruit cake", None) is None          # no false trigger on the word 'dates'
    assert worldnote.clock_note("My mother has a day job", None) is None


def test_live_look_triggers_and_note(tmp_path):
    from core import worldnote as w
    for yes in ("Can you show me the cameras?", "is anyone at the back door", "look at the patio camera", "do you see anything on the camera right now"):
        assert w.wants_live_look(yes), yes
    for no in ("Which cats were out today?", "what did the camera see last night", "how are you", "what is the capital of France"):
        assert not w.wants_live_look(no), no
    assert w.wants_live_look("and the patio?", ("have you checked the cameras?",))
    (tmp_path / "config").mkdir()
    for name in ("watch", "watch-patio"):
        (tmp_path / "data" / name).mkdir(parents=True)
    (tmp_path / "config" / "watch-patio.json").write_text("{}")
    (tmp_path / "data" / "watch" / "status.json").write_text('{"view": "back door"}')
    for name in ("watch", "watch-patio"):
        (tmp_path / "data" / name / "live.jpg").write_bytes(b"\xff\xd8fake")
    note = w.live_look_note(tmp_path, look=lambda jpeg: "A cat sleeps on a bed. No people.")
    assert "Live camera look" in note and "Front camera" in note and "back door" in note and "Patio camera" in note and "No people" in note
    def broken(jpeg): raise OSError("no")
    assert "could not look" in w.live_look_note(tmp_path, look=broken)
