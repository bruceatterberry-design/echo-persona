from datetime import datetime

from core.presence import Presence


def t(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S").timestamp()


def ev(when, view="back door", conf=0.8, what="person"):
    return {"type": "motion", "view": view, "start": when, "seen": [{"what": what, "best_conf": conf}]}


class Clock:
    def __init__(self, s): self.now = t(s)
    def __call__(self): return self.now


def test_the_directive_sequence_arrive_once_leave_once_no_repeats():
    c = Clock("2026-11-24T05:30:00"); p = Presence(c)
    a = p.feed([ev("2026-11-24T05:30:00")]); assert [x["kind"] for x in a] == ["arrive"]
    c.now = t("2026-11-24T05:31:00")
    assert p.feed([ev("2026-11-24T05:30:00"), ev("2026-11-24T05:30:40"), ev("2026-11-24T05:31:00")]) == []     # the same visit: nothing repeated
    n1 = p.note(); assert "back door" in n1 and "not identified" in n1
    assert p.note() == ""                                                                                      # told once
    c.now = t("2026-11-24T05:40:00")
    assert [x["kind"] for x in p.feed([])] == ["leave"]                                                         # nobody for 5 minutes
    c.now = t("2026-11-24T05:45:00")
    assert [x["kind"] for x in p.feed([ev("2026-11-24T05:44:00")])] == ["quiet"]                                # back within 15 minutes: not announced again
    c.now = t("2026-11-24T06:30:00")
    assert [x["kind"] for x in p.feed([ev("2026-11-24T06:30:00")])] == ["arrive"]                               # a new visit later: announced


def test_street_passers_weak_detections_and_animals_are_ignored():
    p = Presence(Clock("2026-11-24T09:00:00"))
    assert p.feed([ev("2026-11-24T09:00:00", view="street"), ev("2026-11-24T09:00:10", conf=0.29), ev("2026-11-24T09:00:20", what="cat")]) == []
    assert p.note() == ""


def test_note_expires():
    c = Clock("2026-11-24T10:00:00"); p = Presence(c)
    p.feed([ev("2026-11-24T10:00:00")]); c.now = t("2026-11-24T10:20:00")
    assert p.note() == ""
