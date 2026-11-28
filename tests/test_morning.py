import json
import time
from pathlib import Path

from echolink import morning as M

NOW = time.mktime(time.strptime("2026-11-19 07:30:00", "%Y-%m-%d %H:%M:%S"))
iso = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(NOW - ago))  # noqa: E731


def make(tmp_path, sweeps=(), alerts=(), restarts=None):
    w = tmp_path / "data" / "watch"
    w.mkdir(parents=True)
    (w / "sweeps.jsonl").write_text("\n".join(json.dumps(s) for s in sweeps))
    (w / "alerts.jsonl").write_text("\n".join(json.dumps(a) for a in alerts))
    if restarts:
        (w / "watchdog.json").write_text(json.dumps(restarts))
    return tmp_path


def night(n, **kw):
    return [{"at": iso(3600 * (13 - i)), "people": 0, "vehicles": 0, "pests": [], **kw} for i in range(n)]


def test_quiet_night_report(tmp_path):
    r = make(tmp_path, night(12))
    d = M.gather(r, NOW)
    assert d["sweeps"] == 12 and d["people"] == 0 and d["expected"] >= 10
    t = M.text(d)
    assert t.startswith("Good morning. 12 sweeps overnight: nobody near the house, no raccoons.") and t.endswith("Camera: healthy all night.") and len(t) <= 300


def test_report_mentions_people_pests_alerts_and_trouble(tmp_path):
    sw = night(5, vehicles=1)
    sw[2]["people"], sw[3]["pests"] = 2, [{"kind": "raccoon", "view": "cats area"}]
    r = make(tmp_path, sw, [{"at": iso(7200), "title": "Someone at the back door"}, {"at": iso(60 * 3600), "title": "Old one"}], {"watch": {"last_restart": NOW - 5000}})
    t = M.text(M.gather(r, NOW))
    assert "2 people seen" in t and "possible raccoon" in t and "5 vehicle sightings" in t and "1 unfamiliar-person alert." in t       # the old alert is outside the window
    assert "restarted watch" in t and "only 5 of about" in t and len(t) <= 300


def test_no_sweeps_and_long_text_is_capped(tmp_path):
    r = make(tmp_path, [])
    assert M.text(M.gather(r, NOW)).startswith("Good morning. No night sweeps were logged.")
    huge = {"sweeps": 9, "expected": 12, "people": 3, "vehicles": 40, "pests": {"raccoon": 2, "opossum": 1, "fox": 1}, "alerts": {"Someone at the back door": 7}, "named": {"the owner": 1, "the loved one": 1, "Jamie": 1},
            "waiting": 156, "restarts": ["watch", "sweep", "identity", "core", "echolink"]}
    t = M.text(huge)
    assert len(t) <= 300 and t.startswith("Good morning.")


def test_sent_once_between_seven_and_eleven_and_only_once(tmp_path):
    r = make(tmp_path, night(6))
    sent = []
    send = lambda m: (sent.append(m), "sent")[1]  # noqa: E731
    early = time.mktime(time.strptime("2026-11-19 06:30:00", "%Y-%m-%d %H:%M:%S"))
    late = time.mktime(time.strptime("2026-11-19 11:30:00", "%Y-%m-%d %H:%M:%S"))
    assert M.send_if_due(r, early, send) == "not yet" and M.send_if_due(r, late, send) == "too late" and not sent
    assert M.send_if_due(r, NOW, send) == "sent" and len(sent) == 1
    assert M.send_if_due(r, NOW + 600, send) == "already sent" and len(sent) == 1
    nxt = NOW + 86400
    assert M.send_if_due(r, nxt, send) == "sent" and len(sent) == 2                              # a new day
    bad = lambda m: "failed: OSError"  # noqa: E731
    r2 = make(tmp_path / "b", [])
    assert M.send_if_due(r2, NOW, bad) == "failed: OSError" and M.send_if_due(r2, NOW + 60, bad) == "already sent"     # a failure is not retried into duplicates
