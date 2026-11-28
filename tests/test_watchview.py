"""The camera snapshot handed to the Home plugin: names only when sure, a clean Cat Roll, plain picture names only."""
import json
import time

from core import watchview as V

NOW = time.mktime(time.strptime("2026-11-16T18:00:00", "%Y-%m-%dT%H:%M:%S"))
CATS = [{"name": "Tigger", "keywords": ["orange", "ginger", "light"]}, {"name": "Pepper", "keywords": ["gray", "grey", "tabby"]},
        {"name": "Shadow", "keywords": ["tuxedo", "black and white"]}, {"name": "Misty", "keywords": ["tortoise", "brown"]}]


def make(tmp_path, animals, alerts=(), files=()):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "cats.json").write_text(json.dumps({"cats": CATS}))
    w = tmp_path / "data" / "watch"
    (w / "snaps").mkdir(parents=True)
    (w / "alerts").mkdir()
    (w / "animals.jsonl").write_text("".join(json.dumps(a) + "\n" for a in animals))
    (w / "alerts.jsonl").write_text("".join(json.dumps(a) + "\n" for a in alerts))
    for f in files:
        (w / "snaps" / f).write_bytes(b"jpg")
    return tmp_path


def cat(at, snap, color="orange", conf=0.9, people=0, sharp=2000, view="cats area", kind="cat"):
    return {"at": at, "view": view, "kind": kind, "color": color, "conf": conf, "people": people, "sharp": sharp, "snap": snap}


def test_names_only_when_exactly_one_cat_fits():
    assert V.identify("orange", CATS) == "Tigger" and V.identify("grey tabby", CATS) == "Pepper"
    assert V.identify("black and white", CATS) == "Shadow" and V.identify("tortoiseshell", CATS) == "Misty"
    assert V.identify("light gray", CATS) == ""            # fits two cats: not sure, so no name
    assert V.identify("black", CATS) == "" and V.identify("", CATS) == "" and V.identify(None, CATS) == ""


def test_roll_keeps_best_per_cat_and_time_of_day_and_drops_bad_pictures(tmp_path):
    a = [cat("2026-11-16T07:00:00", "a.jpg", sharp=500), cat("2026-11-16T07:30:00", "b.jpg", sharp=2500),     # same cat, morning: b is sharper
         cat("2026-11-16T07:40:00", "c.jpg", color="grey", sharp=2000),                                       # another cat, same hour: kept
         cat("2026-11-16T12:00:00", "d.jpg", people=1),                                                       # a person in the frame: out
         cat("2026-11-16T13:00:00", "e.jpg", conf=0.5),                                                       # not sure it is a cat: out
         cat("2026-11-16T14:00:00", "gone.jpg"),                                                              # picture was deleted: out
         cat("2026-11-16T15:00:00", "f.jpg", kind="raccoon"),                                                 # not a cat: out of the roll
         cat("2026-11-16T16:00:00", "g.jpg", color="black")]                                                  # a cat, name not sure
    s = V.snapshot(make(tmp_path, a, files=["a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg", "f.jpg", "g.jpg"]), NOW)
    assert sorted(r["snap"] for r in s["roll"]) == ["b.jpg", "c.jpg", "g.jpg"]
    by = {r["snap"]: r for r in s["roll"]}
    assert by["b.jpg"]["name"] == "Tigger" and by["b.jpg"]["bucket"] == "morning" and by["c.jpg"]["name"] == "Pepper" and by["g.jpg"]["name"] == ""
    assert s["seen_today"] == ["Tigger", "Pepper", "a cat"] or sorted(s["seen_today"]) == ["Tigger", "Pepper", "a cat"]
    assert [r["at"] for r in s["roll"]] == sorted((r["at"] for r in s["roll"]), reverse=True)           # newest first


def test_alerts_old_and_untitled_dropped_and_image_names_checked(tmp_path):
    al = [{"at": "2026-11-16T17:00:00", "kind": "package", "title": "A package may have been delivered", "text": "x", "images": ["z.jpg", "../x.jpg", "y.png"], "loud": True},
          {"at": "2026-11-16T17:01:00", "kind": "delivery_check", "text": "nothing new"},
          {"at": "2026-11-01T17:00:00", "kind": "package", "title": "old", "images": []}]
    s = V.snapshot(make(tmp_path, [], al), NOW)
    assert len(s["alerts"]) == 1 and s["alerts"][0]["images"] == ["z.jpg"] and s["alerts"][0]["loud"] is True


def test_image_path_plain_jpg_only(tmp_path):
    r = make(tmp_path, [], files=["ok.jpg"])
    (tmp_path / "data" / "watch" / "secret.jpg").write_bytes(b"x")
    assert V.image_path("ok.jpg", r) is not None
    for bad in ("../secret.jpg", "snaps/ok.jpg", "ok.png", "", ".jpg", "a/../ok.jpg"):
        assert V.image_path(bad, r) is None


def test_missing_data_gives_an_empty_snapshot_not_an_error(tmp_path):
    s = V.snapshot(tmp_path, NOW)
    assert s["roll"] == [] and s["alerts"] == [] and s["cats"] == [] and s["status"]["view"] is None


def test_state_is_light_and_reports_hold_views_and_live_age(tmp_path):
    w = tmp_path / "data" / "watch"
    w.mkdir(parents=True)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "watch_views.json").write_text(json.dumps({"views": {"street": {"label": "Street", "preset_token": "1"}, "back door": {"label": "Back door", "preset_token": "6"}}}))
    (w / "status.json").write_text(json.dumps({"view": "custom", "phase": "learning", "at": "x", "dark": True, "hold": {"view": "custom", "until": "2026-11-16T19:00:00"}, "secret": "no"}))
    (w / "live.jpg").write_bytes(b"x")
    s = V.state(tmp_path, now=time.time() + 5)
    assert [v["id"] for v in s["views"]] == ["street", "back door"] and s["status"]["hold"]["view"] == "custom" and "secret" not in s["status"]
    assert s["live_age"] in (5, 6)
    assert V.state(tmp_path / "nothing")["views"] == [] and V.state(tmp_path / "nothing")["live_age"] is None
