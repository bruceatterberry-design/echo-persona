import json
import sqlite3
import time
from pathlib import Path
import pytest
from echolink import greet, sweeplogic as L

NOW = time.mktime(time.strptime("2026-11-19 09:30:00", "%Y-%m-%d %H:%M:%S"))


def test_should_sweep_rules():
    dark = {"dark": True}
    assert L.should_sweep(dark, 0, NOW) == (True, "ok")
    assert not L.should_sweep({"dark": False}, 0, NOW)[0]
    assert not L.should_sweep({**dark, "sos": {"on": 1}}, 0, NOW)[0] and not L.should_sweep({**dark, "light": {"on": 1}}, 0, NOW)[0]
    assert not L.should_sweep({**dark, "hold": {"view": "x"}}, 0, NOW)[0]                       # the owner is steering
    assert L.should_sweep({**dark, "hold": {"view": "x"}}, 0, NOW, ours_until=NOW + 100)[0]     # ... but our own hold is fine
    assert not L.should_sweep(dark, NOW - 1800, NOW)[0] and L.should_sweep(dark, NOW - 3400, NOW)[0]


def test_follow_rules_and_nudge_directions():
    assert L.should_follow("back door", False) and L.should_follow("raccoon path", True)
    assert not L.should_follow("street", False) and not L.should_follow("street", True) and L.should_follow("street", True, in_sweep=True)
    assert L.nudge_for((600, 300, 700, 400), 1280, 720) is None                                 # centred
    assert L.nudge_for((50, 300, 150, 400), 1280, 720) == (-1, 0)                               # person at the left -> look left
    assert L.nudge_for((1100, 300, 1200, 400), 1280, 720) == (1, 0)
    assert L.nudge_for((600, 20, 700, 120), 1280, 720) == (0, 1)                                # near the top -> look up
    assert L.nudge_for((600, 600, 700, 700), 1280, 720) == (0, -1)
    assert L.follow_done(3, NOW, NOW + 1) and L.follow_done(0, NOW, NOW + 181) and not L.follow_done(1, NOW, NOW + 60)


def test_judge():
    assert L.judge([], set()) == "pending"
    assert L.judge([{"status": "named", "name": "the loved one"}], set()) == "known"
    assert L.judge([{"status": "auto", "name": "the owner"}], {"the owner"}) == "known"
    assert L.judge([{"status": "unknown", "name": None}], {"the owner"}) == "unknown"
    assert L.judge([{"status": "named", "name": "the loved one"}, {"status": "unknown", "name": None}], set()) == "unknown"
    assert L.judge([{"status": "stranger", "name": None}], set()) == "known"                    # the owner said so


def make_root(tmp_path, rows):
    (tmp_path / "data" / "faces").mkdir(parents=True)
    (tmp_path / "config").mkdir()
    c = sqlite3.connect(tmp_path / "data" / "faces" / "faces.sqlite")
    c.executescript("CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT, kind TEXT);"
                    "CREATE TABLE subjects(id INTEGER PRIMARY KEY, at TEXT, view TEXT, snap TEXT, kind TEXT, person INTEGER, sim REAL, status TEXT, track INTEGER);"
                    "INSERT INTO people VALUES (1,'the owner','self'),(2,'the loved one','person'),(3,'Morgan','person');")
    for i, (person, at, sim, status, track) in enumerate(rows):
        c.execute("INSERT INTO subjects VALUES (?,?,?,?,?,?,?,?,?)", (i, time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(NOW - at)), "back door", f"s{i}.jpg", "person", person, sim, status, track))
    c.commit()
    c.close()
    return tmp_path


class Phone:
    def __init__(self):
        self.sent = []

    def text(self, user, name, number, body, image=None):
        self.sent.append((user, number, body, image))


ASK = lambda p: json.dumps({"text": "Good morning, the loved one! I hope you have a great day.", "flowers": False})  # noqa: E731


def test_candidates_need_a_strong_match(tmp_path):
    r = make_root(tmp_path, [(2, 60, 0.52, "auto", 1), (1, 60, 0.58, "auto", 2), (1, 30, 0.60, "auto", 2), (3, 60, 0.9, "named", 5), (1, 3000, 0.9, "auto", 9)])
    c = greet.candidates(r, NOW, greet.settings(r))
    assert [x["who"] for x in c] == ["the owner"]                       # the loved one 0.52 once is too weak; Morgan isn't greeted; the old one is out of the window


def test_greeting_sent_to_owner_not_loved_one_until_enabled(tmp_path):
    r = make_root(tmp_path, [(2, 60, 0.9, "named", 1)])
    (r / "config" / "greetings.json").write_text(json.dumps({"owner_to": "+15555550100", "chance": 1.0}))
    ph = Phone()
    out = greet.run_once(r, NOW, ph, ASK, rand=lambda: 0.0)
    assert out and out["sent"] is False and not ph.sent                       # the loved one is off: nothing texted
    assert "the loved one's greetings are off" in (r / "data" / "greetings" / "log.jsonl").read_text()


def test_loved_one_greeting_when_enabled_signed_as_echo_and_rate_limited(tmp_path):
    r = make_root(tmp_path, [(2, 60, 0.9, "named", 1)])
    (r / "config" / "greetings.json").write_text(json.dumps({"loved_one_ok": True, "loved_one_to": "+15555550100", "chance": 1.0}))
    ph = Phone()
    out = greet.run_once(r, NOW, ph, ASK, rand=lambda: 0.0)
    assert out["sent"] and ph.sent[0][0] == "loved_one" and ph.sent[0][1] == "+15555550100" and ph.sent[0][2].endswith("- Echo")
    assert greet.run_once(r, NOW + 600, ph, ASK, rand=lambda: 0.0) is None and len(ph.sent) == 1   # the gap


def test_greeting_to_owner_and_quiet_hours_and_coin(tmp_path):
    r = make_root(tmp_path, [(1, 60, 0.9, "named", 1)])
    (r / "config" / "greetings.json").write_text(json.dumps({"owner_to": "+15555550100", "chance": 0.5}))
    ph = Phone()
    assert greet.run_once(r, NOW, ph, ASK, rand=lambda: 0.9) is None and not ph.sent        # the coin said not now
    night = time.mktime(time.strptime("2026-11-19 23:30:00", "%Y-%m-%d %H:%M:%S"))
    assert greet.quiet(night, greet.settings(r)) and not greet.quiet(NOW, greet.settings(r))
    assert greet.run_once(r, NOW + 30, ph, ASK, rand=lambda: 0.1) is None                  # no second coin flip within 20 minutes
    r2 = make_root(tmp_path / "b", [(1, 60, 0.9, "named", 1)])
    (r2 / "config" / "greetings.json").write_text(json.dumps({"owner_to": "+15555550100", "chance": 0.5}))
    out = greet.run_once(r2, NOW, ph, ASK, rand=lambda: 0.1)
    assert out["sent"] and ph.sent[0][0] == "owner" and "- Echo" not in ph.sent[0][2]
    day2 = greet.run_once(r2, NOW + 8 * 3600, ph, ASK, rand=lambda: 0.1)                      # later the same day: the 6-hour gap has passed but there is no sighting any more
    assert day2 is None


def test_compose_falls_back_and_daypart():
    def boom(p):
        raise OSError("model down")
    g = greet.compose("the loved one", "morning", "9:30 AM", [], boom)
    assert g["text"].startswith("Good morning, the loved one") and g["flowers"] is False
    assert [greet.daypart(time.mktime(time.strptime(f"2026-11-19 {h}:00", "%Y-%m-%d %H:%M"))) for h in (6, 12, 15, 19, 2)] == ["morning", "midday", "afternoon", "evening", "night"]


def test_picture_only_from_pics_folder(tmp_path):
    from echolink.macphone import MacPhone, PhoneError
    mp = MacPhone(tmp_path / "calls")
    bad = tmp_path / "x.jpg"
    bad.write_bytes(b"x" * 100)
    with pytest.raises(PhoneError):
        mp.text("owner", "the owner", "+15555550100", "hi", image=bad)


def test_compose_rejects_appearance_and_camera_talk():
    bad = iter(['{"text": "Hey the owner, looking good out there!", "flowers": false}', '{"text": "I saw you on the camera, hello!", "flowers": false}'])
    g = greet.compose("the owner", "midday", "1:00 PM", [], lambda p: next(bad))
    assert g["text"].startswith("Hi the owner")                                    # both tries broke a rule -> the plain fallback
    ok = greet.compose("the loved one", "morning", "9:00 AM", [], lambda p: '{"text": "Good morning, the loved one! Hope today is a good one.", "flowers": true}')
    assert ok["flowers"] is True and ok["text"].startswith("Good morning, the loved one")


def test_each_person_can_switch_greetings_off_and_on(tmp_path):
    r = make_root(tmp_path, [(2, 60, 0.9, "named", 1), (1, 60, 0.9, "named", 2)])
    (r / "config" / "greetings.json").write_text(json.dumps({"owner_to": "+15555550100", "loved_one_ok": True, "loved_one_to": "+15555550100", "chance": 1.0}))
    assert greet.is_on(r, "loved_one") and greet.is_on(r, "owner")
    assert "turned my greetings off" in greet.apply_command(r, "loved_one", "Echo, please stop the greetings")
    assert not greet.is_on(r, "loved_one") and greet.is_on(r, "owner")                        # only the loved one's switch moved
    ph = Phone()
    out = greet.run_once(r, NOW, ph, ASK, rand=lambda: 0.0)
    assert out["who"] == "the owner" and [p[0] for p in ph.sent] == ["owner"]               # the loved one's sighting is skipped, the owner's still greeted
    assert "back on" in greet.apply_command(r, "loved_one", "turn the greetings back on")
    assert greet.is_on(r, "loved_one")


def test_greeting_commands_parse_and_need_a_known_speaker(tmp_path):
    p = greet.parse_command
    for t in ("stop the greetings", "Echo, turn off the greetings please", "no more greetings", "I don't want greetings anymore", "pause greetings", "greetings off"):
        assert p(t) == "off", t
    for t in ("turn the greetings back on", "turn greetings on", "start the greetings again", "greetings back on", "you can send me greetings again"):
        assert p(t) == "on", t
    for t in ("good morning echo", "what a nice greeting", "stop it", "turn on the lights"):
        assert p(t) is None, t
    assert "not sure who's asking" in greet.apply_command(tmp_path, None, "stop the greetings") and not (tmp_path / "data").exists()
    assert greet.apply_command(tmp_path, "loved_one", "how are you") is None


# ---------- gentle, efficient camera movement ----------
VIEWS = {"street": (-0.388, -0.73), "side yard": (-0.022, -1.0), "raccoon path": (0.147, -1.0), "cats area": (0.26, -1.0), "treat time": (0.372, -1.0), "back door": (0.429, -0.47)}


def test_route_is_one_pass_from_the_nearest_end():
    assert L.route(VIEWS, "street") == ["street", "side yard", "raccoon path", "cats area", "treat time", "back door"]
    assert L.route(VIEWS, "back door") == ["back door", "treat time", "cats area", "raccoon path", "side yard", "street"]            # starts at the near end, runs the other way
    assert L.route(VIEWS, "raccoon path")[0] in ("street", "back door") and L.route(VIEWS, None)[0] == "street" and L.route({}, "x") == []
    one_pass = L.travel(VIEWS, L.route(VIEWS, "street"), "street")
    zigzag = L.travel(VIEWS, ["street", "back door", "side yard", "treat time", "raccoon path", "cats area"], "street")
    assert one_pass < 0.6 * zigzag and L.travel(VIEWS, L.route(VIEWS, "back door"), "back door") == one_pass                              # same cost either direction


def test_nudge_governor_prevents_twitching():
    g = L.NudgeGovernor()
    t = 1000.0
    assert not g.allow(-1, 0, t)                                    # one blip is not enough
    assert g.allow(-1, 0, t + 1) and True
    g.done(t + 1)
    assert not g.allow(-1, 0, t + 1.5) and not g.allow(-1, 0, t + 2.0)       # too soon after the last one
    assert not g.allow(1, 0, t + 4) and not g.allow(-1, 0, t + 5)             # direction flipped: starts counting again
    assert g.allow(-1, 0, t + 6)
    g.done(t + 6)
    for i in range(20):                                                       # a runaway would be capped per minute
        now = t + 10 + i * 3
        if g.allow(1, 0, now) or g.allow(1, 0, now + 0.1):
            g.done(now + 0.1)
    assert len([x for x in g.times if x > t + 10]) <= L.NudgeGovernor.PER_MINUTE + 1
    g2 = L.NudgeGovernor()
    g2.total = L.NudgeGovernor.PER_VISIT
    assert not g2.allow(1, 0, t) and not g2.allow(1, 0, t + 1)                # the per-visit cap


def test_nudge_dead_zone_is_wider():
    assert L.nudge_for((420, 300, 520, 400), 1280, 720) is None               # a bit off centre: leave the camera alone
    assert L.nudge_for((40, 300, 140, 400), 1280, 720) == (-1, 0)


# ---------- the camera's nod and the text after a recognition ----------
def test_nod_claim_once_per_key_and_per_half_hour(tmp_path):
    from echolink import hello
    assert hello.NOD == [(0, 1), (0, -1), (0, 1), (0, -1)]                                       # up, down, up, down: ends where it began
    assert sum(dy for _, dy in hello.NOD) == 0 and all(dx == 0 for dx, _ in hello.NOD)
    assert hello.claim(tmp_path, "loved_one", "visit:1", NOW) is True
    assert hello.claim(tmp_path, "loved_one", "visit:1", NOW + 5) is False                           # the same visit/request never nods twice
    assert hello.claim(tmp_path, "loved_one", "visit:2", NOW + 600) is False                         # a new visit 10 minutes later is not a fresh recognition
    assert hello.claim(tmp_path, "loved_one", "visit:3", NOW + 2000) is True                         # 30+ minutes later it is
    assert hello.claim(tmp_path, "loved_one", "req:9", NOW + 2100, force=True) is True               # but when she ASKED to be followed, it always is (once per request)
    assert hello.claim(tmp_path, "Taylor", "visit:4", NOW) is False and hello.claim(tmp_path, "owner", "visit:5", NOW) is True   # only the three


def _cfg(r, **kw):
    (r / "config").mkdir(exist_ok=True)
    (r / "config" / "greetings.json").write_text(json.dumps({"owner_to": "+15555550100", "loved_one_ok": True, "loved_one_to": "+15555550100", **kw}))


def test_recognition_text_goes_to_each_persons_own_phone_once_per_part_of_day(tmp_path):
    ph = Phone()
    _cfg(tmp_path)
    r = greet.send_recognition(tmp_path, "the loved one", NOW, ph, ASK)
    assert r["sent"] and ph.sent[0][0] == "loved_one" and ph.sent[0][1] == "+15555550100" and ph.sent[0][2].endswith("- Echo") and r["part"] == "morning"
    assert greet.send_recognition(tmp_path, "the loved one", NOW + 600, ph, ASK) is None                    # already texted this morning
    assert greet.send_recognition(tmp_path, "the owner", NOW + 600, ph, ASK)["sent"] and ph.sent[1][1] == "+15555550100" and "- Echo" not in ph.sent[1][2]
    afternoon = NOW + 6 * 3600                                                                      # 3:30 PM: a new part of the day, a new text
    assert greet.send_recognition(tmp_path, "the loved one", afternoon, ph, ASK)["part"] == "afternoon" and len(ph.sent) == 3


def test_recognition_text_respects_switches_quiet_hours_and_loved_one_consent(tmp_path):
    ph = Phone()
    _cfg(tmp_path, loved_one_ok=False)
    out = greet.send_recognition(tmp_path, "the loved one", NOW, ph, ASK)
    assert out["sent"] is False and not ph.sent                                                    # the loved one has not agreed to texts: nothing sent
    _cfg(tmp_path)
    greet.set_on(tmp_path, "owner", False, NOW)
    assert greet.send_recognition(tmp_path, "the owner", NOW + 60, ph, ASK) is None and not ph.sent    # his own switch is off
    night = time.mktime(time.strptime("2026-11-19 23:30:00", "%Y-%m-%d %H:%M:%S"))
    greet.set_on(tmp_path, "owner", True, NOW)
    assert greet.send_recognition(tmp_path, "the owner", night, ph, ASK) is None                       # never at night
    assert greet.send_recognition(tmp_path, "Jamie", NOW, ph, ASK) is None and greet.send_recognition(tmp_path, "Taylor", NOW, ph, ASK) is None   # no number for her: the nod only
    assert not ph.sent


def test_a_failed_recognition_text_never_becomes_two(tmp_path):
    class Boom:
        def text(self, *a, **k):
            raise OSError("messages is down")
    _cfg(tmp_path)
    assert greet.send_recognition(tmp_path, "the owner", NOW, Boom(), ASK) is None
    assert greet.send_recognition(tmp_path, "the owner", NOW + 30, Phone(), ASK) is None            # the part of the day was claimed first: no retry spam
