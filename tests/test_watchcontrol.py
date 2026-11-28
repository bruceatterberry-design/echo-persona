"""The camera controls a Home screen may ask for: saved views, small nudges, release. Everything else is refused and writes nothing."""
import json

from core import watchcontrol as C

KNOWN = {"street": {"label": "Street", "preset_token": "1"}, "back door": {"label": "Back door", "preset_token": "6"}}


def make(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "watch_views.json").write_text(json.dumps({"views": KNOWN, "rest_view": "street"}))
    return tmp_path


def test_goto_only_saved_views_and_minutes_are_snapped_to_the_allowed_set():
    assert C.validate({"do": "goto", "name": "Street", "minutes": 15}, KNOWN) == {"do": "goto", "name": "street", "minutes": 15}
    assert C.validate({"do": "goto", "name": "back door", "minutes": 7}, KNOWN)["minutes"] == 5            # nearest allowed
    assert C.validate({"do": "goto", "name": "back door", "minutes": 9999}, KNOWN)["minutes"] == 120       # never hold forever
    assert C.validate({"do": "goto", "name": "back door", "minutes": "abc"}, KNOWN)["minutes"] == C.DEFAULT_MINUTES
    for bad in ("the moon", "", "../x", None):
        assert C.validate({"do": "goto", "name": bad}, KNOWN) is None


def test_nudge_is_one_small_step_in_one_of_eight_directions():
    assert C.validate({"do": "nudge", "dx": -1, "dy": 0}, KNOWN) == {"do": "nudge", "dx": -1, "dy": 0, "minutes": 15}
    assert C.validate({"do": "nudge", "dx": 1, "dy": 1, "minutes": 60}, KNOWN)["minutes"] == 60
    for bad in ({"dx": 0, "dy": 0}, {"dx": 5, "dy": 0}, {"dx": "a", "dy": 0}, {"dx": 0.5, "dy": 1.5}):
        assert C.validate({"do": "nudge", **bad}, KNOWN) is None


def test_release_and_unknown_actions():
    assert C.validate({"do": "release"}, KNOWN) == {"do": "release"}
    for bad in ({"do": "reboot"}, {"do": "set_password", "value": "x"}, {"do": "zoom"}, {}, "goto", None, 5, {"do": None}):
        assert C.validate(bad, KNOWN) is None


def test_apply_writes_one_command_file_with_clean_fields_only(tmp_path):
    r = make(tmp_path)
    out = C.apply({"do": "goto", "name": "street", "minutes": 15, "password": "x", "extra": "y"}, r, now=1000.0)
    assert out["ok"] is True and "Street" in out["say"] and "15 minutes" in out["say"]
    rec = json.loads((r / "data" / "watch" / "command.json").read_text())
    assert rec["do"] == "goto" and rec["name"] == "street" and rec["minutes"] == 15 and set(rec) == {"do", "name", "minutes", "id", "at"}
    assert (oct((r / "data" / "watch" / "command.json").stat().st_mode & 0o777)) == "0o600"


def test_refused_requests_write_nothing(tmp_path):
    r = make(tmp_path)
    out = C.apply({"do": "goto", "name": "the moon"}, r)
    assert out["ok"] is False and not (r / "data" / "watch" / "command.json").exists()
    assert C.apply("not a dict", r)["ok"] is False and C.apply({"do": "nudge", "dx": 0, "dy": 0}, r)["ok"] is False
    assert not (r / "data" / "watch" / "command.json").exists()


def test_missing_views_file_refuses_instead_of_crashing(tmp_path):
    out = C.apply({"do": "goto", "name": "street"}, tmp_path)
    assert out["ok"] is False


def test_delete_removes_only_a_plain_named_snapshot_and_logs_it(tmp_path):
    r = make(tmp_path)
    snaps = r / "data" / "watch" / "snaps"
    snaps.mkdir(parents=True)
    (snaps / "a.jpg").write_bytes(b"x")
    (snaps / "a_boxed.jpg").write_bytes(b"x")
    (snaps / "keep.jpg").write_bytes(b"x")
    (r / "data" / "watch" / "live.jpg").write_bytes(b"x")
    out = C.apply({"do": "delete", "name": "a.jpg"}, r, now=1000.0)
    assert out["ok"] is True and not (snaps / "a.jpg").exists() and not (snaps / "a_boxed.jpg").exists() and (snaps / "keep.jpg").exists()
    assert json.loads((r / "data" / "watch" / "deleted.jsonl").read_text().splitlines()[0])["name"] == "a.jpg"
    assert C.apply({"do": "delete", "name": "a.jpg"}, r)["ok"] is False                         # already gone: says so, no crash
    for bad in ("../../config/watch_views.json", "live.jpg", "keep.png", "snaps/keep.jpg", "", "..jpg/", None):
        assert C.apply({"do": "delete", "name": bad}, r)["ok"] is False
    assert (snaps / "keep.jpg").exists() and (r / "data" / "watch" / "live.jpg").exists() and (r / "config" / "watch_views.json").exists()
    assert not (r / "data" / "watch" / "command.json").exists()                                  # a delete never becomes a camera command


def test_hold_to_turn_move_and_stop():
    assert C.validate({"do": "move", "dx": -1, "dy": 0}, KNOWN) == {"do": "move", "dx": -1, "dy": 0, "minutes": 15}
    assert C.validate({"do": "move", "dx": 1, "dy": -1, "minutes": 60}, KNOWN)["minutes"] == 60
    for bad in ({"dx": 0, "dy": 0}, {"dx": 2, "dy": 0}, {"dx": "x", "dy": 0}, {"dx": 0.5, "dy": 0}):
        assert C.validate({"do": "move", **bad}, KNOWN) is None
    assert C.validate({"do": "stop"}, KNOWN) == {"do": "stop", "minutes": 15}
    assert C.validate({"do": "stop", "minutes": 999}, KNOWN)["minutes"] == 120


def test_light_and_snapshot_validation():
    assert C.validate({"do": "light", "on": True}, KNOWN) == {"do": "light", "on": True, "minutes": 10}
    assert C.validate({"do": "light", "on": True, "minutes": 999}, KNOWN)["minutes"] == 30       # never left on for long
    assert C.validate({"do": "light", "on": False}, KNOWN)["on"] is False
    for bad in ({"on": "yes"}, {"on": 1}, {"on": None}, {}):
        assert C.validate({"do": "light", **bad}, KNOWN) is None
    assert C.validate({"do": "snapshot", "path": "/etc/passwd"}, KNOWN) == {"do": "snapshot"}     # nothing but the request itself survives


def test_snapshot_waits_for_the_matching_answer_and_refuses_odd_names(tmp_path, monkeypatch):
    import threading
    r = make(tmp_path)
    d = r / "data" / "watch"
    (d / "snapshots").mkdir(parents=True)
    (d / "snapshots" / "good.jpg").write_bytes(b"x")

    def service():                                   # stands in for the camera service
        import time as _t
        for _ in range(100):
            c = d / "command.json"
            if c.exists():
                cid = json.loads(c.read_text())["id"]
                (d / "snapshot_done.json").write_text(json.dumps({"id": "someone-else", "ok": True, "name": "good.jpg"}))   # a stale answer must be ignored
                _t.sleep(0.3)
                (d / "snapshot_done.json").write_text(json.dumps({"id": cid, "ok": True, "name": "good.jpg"}))
                return
            _t.sleep(0.05)
    th = threading.Thread(target=service); th.start()
    out = C.snapshot(r, wait=5)
    th.join()
    assert out["ok"] is True and out["name"] == "good.jpg"
    (d / "snapshot_done.json").unlink()

    def liar():
        import time as _t
        for _ in range(100):
            if (d / "command.json").exists():
                cid = json.loads((d / "command.json").read_text())["id"]
                (d / "snapshot_done.json").write_text(json.dumps({"id": cid, "ok": True, "name": "../../config/watch_views.json"}))
                return
            _t.sleep(0.05)
    th = threading.Thread(target=liar); th.start()
    assert C.snapshot(r, wait=3)["ok"] is False        # a path trick in the answer is refused
    th.join()
    assert C.snapshot(tmp_path / "nowhere", wait=0.3)["ok"] is False                 # nobody answers: a plain "took too long"


def test_sos_start_and_stop_carry_nothing_else():
    assert C.validate({"do": "sos", "minutes": 999, "name": "x"}, KNOWN) == {"do": "sos"}
    assert C.validate({"do": "sos_stop"}, KNOWN) == {"do": "sos_stop"}
    assert C.validate({"do": "SOS"}, KNOWN) is None and C.validate({"do": "sos2"}, KNOWN) is None
