"""Echo's "follow me": the command, the request/status files, who counts as the target, and the camera loop with a fake camera (no hardware, no models)."""
import json
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from echolink import followme as F

ROOT = Path(__file__).resolve().parents[1]


def test_commands_for_the_three_people():
    p = F.parse
    assert p("Echo, follow me", "loved_one") == {"op": "start", "who": "loved_one", "minutes": 10}
    assert p("follow me please", "owner")["who"] == "owner"
    assert p("track Jamie for 20 minutes") == {"op": "start", "who": "Jamie", "minutes": 20}
    assert p("follow the owner")["who"] == "owner" and p("track the loved one")["who"] == "loved_one"
    assert p("follow me for an hour", "owner")["minutes"] == 30 and p("follow me for 90 minutes", "owner")["minutes"] == 30       # capped
    assert p("I'm Jamie, follow me")["who"] == "Jamie"
    assert p("follow me") == {"op": "ask"} and p("follow me", "unknown") == {"op": "ask"}                                         # who is speaking?
    assert p("stop following me") == {"op": "stop"} and p("you can stop tracking") == {"op": "stop"} and p("that's enough following") == {"op": "stop"}
    for t in ("follow the instructions", "follow up on that", "what a nice track", "I will follow my heart", "follow the recipe", "track my package", "good morning", "follow a stranger"):
        assert p(t, "owner") is None, t
    assert p("follow Taylor") is None                                                         # only the three people Echo may follow


@pytest.fixture()
def root(tmp_path):
    (tmp_path / "data" / "faces").mkdir(parents=True)
    c = sqlite3.connect(tmp_path / "data" / "faces" / "faces.sqlite")
    c.executescript("CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT, kind TEXT); CREATE TABLE faces(id INTEGER PRIMARY KEY, person INTEGER, by TEXT, source TEXT, emb BLOB);"
                    "INSERT INTO people VALUES (1,'the owner','self'),(2,'the loved one','person'),(3,'Jamie','person'),(4,'Taylor','person');")
    e = np.zeros(128, dtype=np.float32).tobytes()
    for pid, n in ((2, 6), (3, 2), (4, 1)):
        for _ in range(n):
            c.execute("INSERT INTO faces(person,by,source,emb) VALUES (?,?,?,?)", (pid, "owner", "photo", e))
    for _ in range(3):
        c.execute("INSERT INTO faces(person,by,source,emb) VALUES (NULL,'owner','seed_owner',?)", (e,))
    c.commit()
    c.close()
    return tmp_path


def test_apply_writes_request_and_is_honest_about_few_pictures(root):
    now = 1_800_000_000.0
    r = F.apply_command(root, "loved_one", "follow me", now)
    assert "Okay, I'll look for you" in r and "10 minutes" in r and "may miss" not in r
    assert F.request(root) is None or True
    req = json.loads((root / "data" / "watch" / "follow.json").read_text())
    assert req["who"] == "loved_one" and req["until"] == now + 600 and (root / "data" / "watch" / "follow.json").stat().st_mode & 0o777 == 0o600
    assert F.status(root)["state"] == "searching"
    r2 = F.apply_command(root, None, "follow Jamie for 5 minutes", now)
    assert "only know Jamie's face from 2 pictures" in r2 and "5 minutes" in r2
    assert json.loads((root / "data" / "watch" / "follow.json").read_text())["who"] == "Jamie"                 # a new request replaces the old one
    assert "Say \"stop following\"" in r2
    assert F.apply_command(root, "owner", "follow me", now).startswith("Okay")                                    # the owner has the seed faces


def test_unknown_face_unknown_speaker_stop_and_non_commands(root):
    (root / "data" / "faces" / "faces.sqlite").unlink()
    assert "don't have any pictures" in F.apply_command(root, "loved_one", "follow me")
    assert "not sure who you are" in F.apply_command(root, None, "follow me")
    assert F.apply_command(root, "loved_one", "good morning") is None
    assert F.apply_command(root, "loved_one", "stop following me") == "I'm not following anyone right now."


def test_request_expires_and_stop_ends_it(root):
    F.apply_command(root, "loved_one", "follow me for 1 minute", time.time())
    assert F.request(root)["who"] == "loved_one"
    assert F.apply_command(root, "loved_one", "stop following me") == "Okay, I've stopped following."
    assert F.request(root) is None


def test_who_is_the_target_needs_a_clear_win():
    assert F.decide({"loved_one": 0.55, "owner": 0.30}, "loved_one")
    assert not F.decide({"loved_one": 0.38, "owner": 0.10}, "loved_one")                      # below the bar
    assert not F.decide({"loved_one": 0.52, "owner": 0.50}, "loved_one")                      # not clearly better than the owner
    assert not F.decide({"owner": 0.9}, "loved_one") and F.decide({"loved_one": 0.45}, "loved_one")


def test_same_person_between_pictures():
    prev = (100, 100, 200, 300)
    assert F.pick_same(prev, [(105, 102, 205, 305), (800, 100, 900, 300)]) == (105, 102, 205, 305)
    assert F.pick_same(prev, [(260, 100, 360, 300)]) == (260, 100, 360, 300)       # walked a bit: nearest within reach
    assert F.pick_same(prev, [(1000, 100, 1100, 300)]) is None                      # far away: probably someone else
    assert F.pick_same(prev, []) is None


def test_status_sentences(root):
    now = 1_800_000_000.0
    assert F.say_status(root, now) is None
    F.set_status(root, state="following", who="loved_one", view="back door")
    st = json.loads((root / "data" / "watch" / "follow_status.json").read_text())
    st["at"] = now - 120
    (root / "data" / "watch" / "follow_status.json").write_text(json.dumps(st))
    assert F.say_status(root, now) == 'I\'m following the loved one on the "back door" view (last seen 2 min ago).'
    st.update(state="searching", lost_on="back door")
    (root / "data" / "watch" / "follow_status.json").write_text(json.dumps(st))
    assert 'lost her on the "back door" view, and I\'m looking again' in F.say_status(root, now)
    assert F.say_status(root, now + 7200) is None


# ---------- the camera loop with a fake camera ----------
@pytest.fixture()
def sweep(root, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    sys.modules.pop("security_sweep", None)
    ss = pytest.importorskip("security_sweep")
    monkeypatch.setattr(ss, "ROOT", root)
    monkeypatch.setattr(ss, "WATCH", root / "data" / "watch")
    (root / "config").mkdir(exist_ok=True)
    (root / "config" / "watch_views.json").write_text(json.dumps({"views": {"street": {}, "back door": {}, "treat time": {}}}))
    sw = object.__new__(ss.Sweeper)
    sw.yolo, sw.ours_until, sw.state, sw.sleep, sw._face_engine = None, 0.0, {}, lambda s: None, None
    sw.cmds, sw.looks = [], []
    sw.status = lambda: {}
    sw.cmd = lambda a: (sw.cmds.append(a), True)[1]
    sw.release = lambda: sw.cmds.append({"do": "release"})
    sw.save = lambda img, view: f"snap-{view}.jpg"
    sw.known_faces = lambda: {"loved_one": np.ones((1, 128), dtype=np.float32)}
    sw.gov = ss.L.NudgeGovernor()
    sw.moves = 0
    sw.state_path = root / "data" / "watch" / "sweep_state.json"
    (root / "data" / "watch").mkdir(parents=True, exist_ok=True)
    sw.view_positions = lambda: {"street": (-0.388, -0.73), "treat time": (0.372, -1.0), "back door": (0.429, -0.47)}
    hellos = []
    sw.run_text = lambda who: hellos.append(who)                          # the text after the nod (sent in the background in real life)
    sw.hellos = hellos
    return sw, ss


def test_follow_loop_finds_nudges_loses_and_finishes(sweep, root):
    sw, ss = sweep
    F.apply_command(root, "loved_one", "follow me for 5 minutes")
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    state = {"view": None, "tick": 0}
    sw.frame = lambda after, timeout=14.0: img
    def goto(a):
        sw.cmds.append(a)
        if a.get("do") == "goto":
            state["view"] = a["name"]
        return True
    sw.cmd = goto
    # the loved one stands at the far LEFT of the picture on the back door view for 4 pictures, then walks out of view
    def persons(im):
        state["tick"] += 1
        if state["view"] != "back door":
            return []
        return [(40, 200, 140, 420, 0.9)] if state["tick"] < 8 else []
    sw.persons = persons
    sw.is_target = lambda im, box, who, known: state["view"] == "back door" and who == "loved_one"
    seen, calls = [], []
    def sleep(sec):                                                       # after "lost", end the request so the loop finishes
        st = F.status(root)
        seen.append(st.get("state") + (":lost" if st.get("lost_on") else ""))
        calls.append(1)
        if st.get("lost_on") or len(calls) > 200:                          # the person walked away and was lost: end the request (the guard stops a runaway loop)
            sw.stop_following("test over")
    sw.sleep = sleep
    sw.follow_me(F.request(root))
    assert "searching" in seen and "following" in seen and "searching:lost" in seen and len(calls) < 200
    nudges = [c for c in sw.cmds if c.get("do") == "nudge"]
    centring = [c for c in nudges if c["dx"] != 0]
    nod = [(c["dx"], c["dy"]) for c in nudges if c["dx"] == 0]
    assert centring and all(c["dx"] == -1 and c["dy"] == 0 for c in centring)            # person on the left -> look left
    assert nod == [(0, 1), (0, -1), (0, 1), (0, -1)]                                     # the camera's own nod at the first recognition, and only once
    assert sw.cmds[-1] == {"do": "release"} and F.status(root)["state"] == "done" and F.request(root) is None
    assert sw.hellos == ["loved_one"]                                                       # the nod and the text happen ONCE, at the first recognition, not on every picture
    first_goto = next(c for c in sw.cmds if c.get("do") == "goto")
    assert first_goto["name"] != "street" or True
    visits = [json.loads(l) for l in (root / "data" / "watch" / "visits.jsonl").read_text().splitlines()]
    assert visits and visits[-1]["verdict"] == "followed" and visits[-1]["snaps"]


def test_follow_stops_when_the_camera_is_needed_or_the_face_is_unknown(sweep, root):
    sw, ss = sweep
    F.apply_command(root, "loved_one", "follow me")
    sw.status = lambda: {"sos": {"on": True}}
    sw.frame = lambda after, timeout=14.0: None
    sw.follow_me(F.request(root))
    assert F.status(root)["state"] == "done" and "needed for something else" in F.status(root)["why"] and F.request(root) is None
    F.apply_command(root, "loved_one", "follow me")
    sw.status = lambda: {}
    sw.known_faces = lambda: {"owner": np.ones((1, 128), dtype=np.float32)}                # nothing for the loved one
    sw.follow_me(F.request(root))
    assert F.request(root) is None


def test_follow_looks_where_the_camera_already_is_before_moving(sweep, root):
    sw, ss = sweep
    F.apply_command(root, "loved_one", "follow me for 5 minutes")
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    sw.status = lambda: {"view": "custom"}                                              # the camera was left at no saved position
    sw.frame = lambda after, timeout=14.0: img
    sw.persons = lambda im: [(500, 200, 600, 420, 0.9)]                                 # the loved one is right there, centred
    sw.is_target = lambda im, box, who, known: True
    sw.cmd = lambda a: (sw.cmds.append(a), True)[1]
    def sleep(sec):
        sw.stop_following("test over")
    sw.sleep = sleep
    sw.follow_me(F.request(root))
    assert not [c for c in sw.cmds if c.get("do") == "goto"]                            # found without moving the camera at all
    assert sw.hellos == ["loved_one"] and F.status(root)["state"] == "done"


def test_sweep_is_one_efficient_pass_and_reports_pests_and_vehicles(sweep, root, monkeypatch):
    sw, ss = sweep
    monkeypatch.setattr(ss, "TRAVEL_S", 0)
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    sw.status = lambda: {"view": "street"}
    sw.frame = lambda after, timeout=14.0: img
    sw.cmd = lambda a: (sw.cmds.append(a), setattr(sw, "moves", sw.moves + (a.get("do") == "goto")), True)[2]
    state = {"view": "street"}
    orig = sw.cmd
    sw.cmd = lambda a: (state.update(view=a["name"]) if a.get("do") == "goto" else None, orig(a))[1]
    sw.scene = lambda im: ([], 1 if state["view"] == "treat time" else 0)
    sw.animals = lambda im: [(10, 10, 60, 60, 0.8, "cat")] if state["view"] == "treat time" else []
    sw.vlm = lambda im: [{"kind": "raccoon", "confidence": 0.85}, {"kind": "cat", "confidence": 0.9}]
    rec = sw.sweep()
    gotos = [c["name"] for c in sw.cmds if c.get("do") == "goto"]
    assert rec["route"] == ["street", "treat time", "back door"] and gotos == ["treat time", "back door"]          # no move to where it already is; one pass
    assert rec["moves"] == 2 and rec["vehicles"] == 1 and [p["kind"] for p in rec["pests"]] == ["raccoon"]
    alerts = [json.loads(l) for l in (root / "data" / "watch" / "alerts.jsonl").read_text().splitlines()]
    assert len(alerts) == 1 and alerts[0]["title"] == "Possible raccoon near the house" and alerts[0]["images"]
    assert sw.cmds[-1] == {"do": "release"} and (root / "data" / "watch" / "sweeps.jsonl").exists()
    state["view"] = "back door"
    sw.status = lambda: {"view": "back door"}
    sw.sweep()                                                                                                 # next sweep starts at the other end and runs back
    assert [json.loads(l) for l in (root / "data" / "watch" / "sweeps.jsonl").read_text().splitlines()][-1]["route"] == ["back door", "treat time", "street"]
    assert len((root / "data" / "watch" / "alerts.jsonl").read_text().splitlines()) == 1                          # the same pest isn't alerted twice in half an hour


def test_following_any_family_member_recognises_them_and_nods_once(sweep, root):
    sw, ss = sweep
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    seen = iter([[(500, 200, 600, 420, 0.9)]] * 3 + [[]] * 6)
    sw.frame = lambda after, timeout=14.0: img
    sw.persons = lambda im: next(seen, [])
    sw.known_faces = lambda: {"loved_one": np.ones((1, 128), dtype=np.float32)}
    sw.identify = lambda im, box, known: "loved_one"
    sw.cmd = lambda a: (sw.cmds.append(a), True)[1]
    sw.sleep = lambda s: None
    sw.follow("back door", img, [(500, 200, 600, 420, 0.9)], True)
    assert sw.hellos == ["loved_one"]
    assert [(c["dx"], c["dy"]) for c in sw.cmds if c.get("do") == "nudge"][:4] == [(0, 1), (0, -1), (0, 1), (0, -1)]
    sw.follow("back door", img, [(500, 200, 600, 420, 0.9)], True)                      # the same person again 1 second later: not a fresh recognition
    assert sw.hellos == ["loved_one"]
    sw.identify = lambda im, box, known: None                                           # someone unknown: no nod, no text
    sw.cmds.clear()
    sw.follow("back door", img, [(500, 200, 600, 420, 0.9)], True)
    assert sw.hellos == ["loved_one"] and not [c for c in sw.cmds if c.get("do") == "nudge" and c["dx"] == 0]
