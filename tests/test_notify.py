"""Texts to the owner only, for enabled kinds, with a daily cap and no repeats; every refusal is quiet and never raises."""
import json

from echolink import notify as N


class Phone:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def text(self, user, name, number, body):
        if self.fail:
            raise RuntimeError("Messages is not available")
        self.sent.append((user, name, number, body))


def _root(tmp_path, **cfg):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "alerts.json").write_text(json.dumps(cfg))
    return tmp_path


def test_sends_only_to_owner_with_the_configured_number(tmp_path):
    r, p = _root(tmp_path, text_owner_to="+15555550100"), Phone()
    assert N.send("camera_package", "A package may have been delivered", r, p, now=1000.0) == "sent"
    assert p.sent == [("owner", "the owner", "+15555550100", "A package may have been delivered")]


def test_off_without_a_number_and_unknown_kinds_are_not_texted(tmp_path):
    p = Phone()
    assert N.send("camera_package", "x", _root(tmp_path, text_owner_to=""), p) == "off"
    r = _root(tmp_path / "b", text_owner_to="+1555") if (tmp_path / "b").mkdir() is None else None
    assert N.send("weather_watch", "x", r, p) == "not enabled"                        # default list is the two camera kinds only
    assert N.send("weather_watch", "x", _root(tmp_path / "c", text_owner_to="+1555", enabled=["weather_watch"]) if (tmp_path / "c").mkdir() is None else None, p) == "sent"
    assert len(p.sent) == 1


def test_same_kind_does_not_repeat_and_daily_cap_holds(tmp_path):
    r, p = _root(tmp_path, text_owner_to="+1555", enabled=["a", "b", "c"], per_day=2, repeat_minutes=20), Phone()
    assert N.send("a", "one", r, p, now=1000.0) == "sent"
    assert N.send("a", "again", r, p, now=1000.0 + 600) == "duplicate"               # 10 minutes later: same kind is held back
    assert N.send("b", "two", r, p, now=1000.0 + 700) == "sent"
    assert N.send("c", "three", r, p, now=1000.0 + 800) == "limit"                    # 2 a day
    assert N.send("a", "next day", r, p, now=1000.0 + 90000) == "sent"                # a new day starts fresh
    assert [s[3] for s in p.sent] == ["one", "two", "next day"]


def test_a_failing_phone_never_raises_and_does_not_use_up_the_cap(tmp_path):
    r = _root(tmp_path, text_owner_to="+1555")
    out = N.send("camera_package", "x", r, Phone(fail=True), now=1000.0)
    assert out.startswith("failed:") and "Messages" in out
    assert N.send("camera_package", "x", r, Phone(), now=1001.0) == "sent"            # the failed try was not counted


def test_message_is_one_short_plain_line(tmp_path):
    r, p = _root(tmp_path, text_owner_to="+1555"), Phone()
    N.send("camera_package", "line one\n\nline   two " + "x" * 400, r, p, now=1.0)
    assert "\n" not in p.sent[0][3] and len(p.sent[0][3]) <= 300


def test_urgent_sos_text_skips_cap_and_repeat_rule_but_not_the_switches(tmp_path):
    r, p = _root(tmp_path, text_owner_to="+1555", enabled=["camera_sos", "other"], per_day=1, repeat_minutes=20), Phone()
    assert N.send("other", "one", r, p, now=1000.0) == "sent"
    assert N.send("camera_sos", "s0", r, p, now=1000.5) in ("limit", "duplicate")       # an ordinary text is held back once the cap is used
    assert N.send("camera_sos", "s1", r, p, now=1001.0, urgent=True) == "sent"          # the cap is used up, an urgent SOS still goes
    assert N.send("camera_sos", "s2", r, p, now=1002.0, urgent=True) == "sent"          # and a second press a moment later too
    assert N.send("camera_sos", "s3", r, p, now=1003.0, urgent=False) in ("limit", "duplicate")
    assert N.send("camera_sos", "s4", r, p, now=1004.0, urgent=True) == "sent"
    off = _root(tmp_path / "off", text_owner_to="", enabled=["camera_sos"]) if (tmp_path / "off").mkdir() is None else None
    assert N.send("camera_sos", "x", off, p, urgent=True) == "off"                      # no number = still off
    nope = _root(tmp_path / "no", text_owner_to="+1555", enabled=["other"]) if (tmp_path / "no").mkdir() is None else None
    assert N.send("camera_sos", "x", nope, p, urgent=True) == "not enabled"             # a kind that is switched off stays off
