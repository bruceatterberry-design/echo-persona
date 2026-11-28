"""Camera alerts for the tablets: quiet list, pictures only by plain filename, own feature switch (the loved one's Notifications stays as it is)."""
import json
import time

from echolink import camera as C
from echolink.features import Features, FEATURES


def _write(watch, rows):
    watch.mkdir(parents=True, exist_ok=True)
    (watch / "alerts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def _at(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - seconds_ago))


def test_alerts_newest_first_quiet_by_default_and_hide_internal_lines(tmp_path):
    _write(tmp_path, [
        {"at": _at(300), "kind": "package", "title": "A package may have been delivered", "text": "new on steps", "images": ["a-zoom.jpg"], "loud": True},
        {"at": _at(200), "kind": "delivery_check", "text": "nothing new"},                     # no title: not shown
        {"at": _at(100), "kind": "person_at_door", "title": "Someone at the back door", "text": "seen", "images": ["../../etc/passwd", "b.jpg"]},
        {"at": _at(10 * 86400), "kind": "package", "title": "too old", "text": "", "images": []},
    ])
    out = C.alerts("owner", tmp_path)
    assert out["count"] == 2 and [i["kind"] for i in out["items"]] == ["person_at_door", "package"]
    assert out["items"][0]["loud"] is False and out["items"][1]["loud"] is True
    assert out["items"][0]["images"] == ["/v1/camera/image/b.jpg"]                                # the traversal name is dropped, not served


def test_clear_hides_only_what_was_showing(tmp_path):
    _write(tmp_path, [{"at": _at(50), "kind": "package", "title": "t", "text": "x", "images": []}])
    first = C.alerts("loved_one", tmp_path)
    C.clear_all("loved_one", [i["id"] for i in first["items"]], tmp_path)
    assert C.alerts("loved_one", tmp_path, cleared=C.cleared_ids("loved_one", tmp_path))["count"] == 0
    assert C.alerts("owner", tmp_path, cleared=C.cleared_ids("owner", tmp_path))["count"] == 1       # clearing is per person
    _write(tmp_path, [{"at": _at(50), "kind": "package", "title": "t", "text": "x", "images": []}, {"at": _at(5), "kind": "person_at_door", "title": "new", "text": "", "images": []}])
    assert C.alerts("loved_one", tmp_path, cleared=C.cleared_ids("loved_one", tmp_path))["count"] == 1         # a newer alert still shows


def test_image_path_only_plain_jpg_names(tmp_path):
    (tmp_path / "alerts").mkdir()
    (tmp_path / "alerts" / "ok.jpg").write_bytes(b"x")
    (tmp_path / "secret.jpg").write_bytes(b"x")
    assert C.image_path("ok.jpg", tmp_path) == tmp_path / "alerts" / "ok.jpg"
    for bad in ("../secret.jpg", "alerts/ok.jpg", "ok.png", "", "a/../ok.jpg", "ok.jpg/", ".jpg"):
        assert C.image_path(bad, tmp_path) is None


def test_feature_is_own_switch_both_tablets_and_loved_one_notifications_untouched(tmp_path):
    f = Features(tmp_path / "f.json")
    (tmp_path / "f.json").write_text(json.dumps({"users": {"loved_one": {"off": ["notifications", "world"]}}}))
    assert "camera" in FEATURES and "camera" in f.resolve("owner") and "camera" in f.resolve("loved_one")
    assert "notifications" not in f.resolve("loved_one")                                           # her earlier choice stays
    f.set("user", "loved_one", "camera", "off")                                                    # and it can be removed from her tablet alone
    assert "camera" not in f.resolve("loved_one") and "camera" in f.resolve("owner")
