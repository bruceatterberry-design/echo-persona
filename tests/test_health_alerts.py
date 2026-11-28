"""A normal day sends nothing; real trouble sends one plain text, once."""
from echolink.health_alerts import decide

H = 3600.0


def run(seq, state=None, start=1000.0, step=60.0):
    msgs, state, t = [], state or {}, start
    for obs in seq:
        out, state = decide(obs, state, t)
        msgs += out
        t += step
    return msgs, state


def test_healthy_everything_sends_nothing():
    ok = {"services": {"core": True, "voice": True}, "tower_online": True, "weather": [],
          "backups": {"mismatched": 0, "drill_ok": True, "memory_days": 0.1, "tm_days": 0.1}}
    assert run([ok] * 50)[0] == []


def test_service_needs_five_checks_then_one_text_per_outage():
    down, up = {"services": {"core": True, "voice": False}}, {"services": {"core": True, "voice": True}}
    assert run([down] * 4)[0] == []                                       # a restart that takes a few minutes is not an alert
    msgs, st = run([down] * 9)
    assert len(msgs) == 1 and msgs[0][0] == "echo_service_down" and "voice" in msgs[0][1]
    msgs2, st = run([up, down] * 3, st)                                   # recovers, flaps: still not 5 in a row
    assert msgs2 == []
    msgs3, _ = run([down] * 6, st)                                        # a NEW outage texts again
    assert len(msgs3) == 1


def test_tower_only_after_six_hours_once():
    off = {"tower_online": False}
    msgs, st = run([off] * 5, step=1 * H)
    assert msgs == []                                                     # 5 hours offline: still quiet (it is off on purpose sometimes)
    msgs, st = run([off] * 3, st, start=1000.0 + 5 * H, step=1 * H)
    assert [m[0] for m in msgs] == ["tower_offline"]                      # one text, even though it stays offline
    msgs, st = run([{"tower_online": True}, off] * 2, st, step=1 * H)     # back, then off again: the clock restarts
    assert msgs == []
    assert run([{"tower_online": None}] * 3)[0] == []                     # a failed check is not bad news


def test_weather_each_severe_warning_once_minor_never():
    tor = {"event": "Tornado Warning", "severity": "Extreme", "headline": "Tornado Warning until 6pm"}
    wind = {"event": "Wind Advisory", "severity": "Minor", "headline": "Wind Advisory"}
    msgs, st = run([{"weather": [tor, wind]}] * 6)
    assert len(msgs) == 1 and "Tornado Warning" in msgs[0][1] and "Wind" not in msgs[0][1]
    flood = {"event": "Flash Flood Warning", "severity": "Severe", "headline": "Flash Flood Warning until 9pm"}
    msgs, _ = run([{"weather": [tor, flood]}], st)
    assert len(msgs) == 1 and "Flash Flood" in msgs[0][1] and "Tornado" not in msgs[0][1]


def test_backup_conditions_once_then_daily_and_clear_when_fixed():
    bad = {"backups": {"mismatched": 2, "drill_ok": True, "memory_days": 0.2, "tm_days": 0.2}}
    msgs, st = run([bad] * 3, step=60)
    assert len(msgs) == 1 and msgs[0][0] == "backup_trouble" and "doesn't match" in msgs[0][1]
    msgs, st = run([bad], st, start=1000.0 + 25 * H)                      # still true a day later: reminded once
    assert len(msgs) == 1
    good = {"backups": {"mismatched": 0, "drill_ok": True, "memory_days": 0.2, "tm_days": 0.2}}
    msgs, st = run([good, bad], st, start=1000.0 + 26 * H)                # fixed, then broken again: texted again right away
    assert len(msgs) == 1
    assert run([{"backups": {"mismatched": None, "drill_ok": None, "memory_days": None, "tm_days": None}}] * 3)[0] == []


def test_state_is_never_changed_in_place():
    s = {"down": {"core": 2}, "down_texted": [], "weather_seen": {}, "backup_texted": {}}
    before = {k: (dict(v) if isinstance(v, dict) else list(v)) for k, v in s.items()}
    decide({"services": {"core": False}}, s, 1.0)
    assert s == before
