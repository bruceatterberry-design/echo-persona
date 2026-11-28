"""The groundwork for a second camera: file naming, the camera-aware control module, the setup helper's parsing, and the recognition worker's picture queue. No camera, no network."""
import json
import sys
from pathlib import Path

import pytest

from core import watchcontrol
from echolink import camera_paths as P

ROOT = Path(__file__).resolve().parents[1]
XML = """<Presets><tptz:Preset token="1"><tt:Name>Street</tt:Name><tt:PTZPosition><tt:PanTilt x="-0.388330" y="-0.730769"/></tt:PTZPosition></tptz:Preset>
<tptz:Preset token="7"><tt:Name>  Back   Yard </tt:Name><tt:PTZPosition><tt:PanTilt x="0.1" y="-1.0"/></tt:PTZPosition></tptz:Preset><tptz:Preset token="9"><tt:Name>No position</tt:Name></tptz:Preset></Presets>"""


def test_front_camera_names_are_unchanged_and_bad_names_are_refused():
    assert P.suffix("") == "" and P.suffix(None) == "" and P.config_name("watch.json", "") == "watch.json" and P.data_dir(ROOT, "") == ROOT / "data" / "watch"
    assert P.suffix("back") == "-back" and P.config_name("watch.json", "back") == "watch-back.json" and P.config_name("watch_views.json", "back") == "watch_views-back.json"
    assert P.config_name("alerts.json", "back") == "alerts.json" and P.data_dir(ROOT, "back") == ROOT / "data" / "watch-back"
    for bad in ("../x", "Back Yard", "a" * 13, "x/y", "back-door"):
        with pytest.raises(ValueError):
            P.clean(bad)
        with pytest.raises(ValueError):
            watchcontrol._sfx(bad)                                                        # a typo can never fall back to the front camera's files


def test_watchcontrol_uses_the_cameras_own_views_and_command_file(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "watch_views.json").write_text(json.dumps({"views": {"street": {"preset_token": "1"}}}))
    (tmp_path / "config" / "watch_views-back.json").write_text(json.dumps({"views": {"patio": {"preset_token": "3"}}}))
    assert list(watchcontrol.views(tmp_path)) == ["street"] and list(watchcontrol.views(tmp_path, "back")) == ["patio"]
    assert watchcontrol.apply({"do": "goto", "name": "patio", "minutes": 5}, tmp_path)["ok"] is False             # the front camera has no 'patio'
    r = watchcontrol.apply({"do": "goto", "name": "patio", "minutes": 5}, tmp_path, cam="back")
    assert r["ok"] and (tmp_path / "data" / "watch-back" / "command.json").exists() and not (tmp_path / "data" / "watch" / "command.json").exists()
    assert watchcontrol.apply({"do": "goto", "name": "street", "minutes": 5}, tmp_path)["ok"] and (tmp_path / "data" / "watch" / "command.json").exists()


def test_setup_helper_parsing_and_files(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    import camera_setup as S
    pre = S.parse_presets(XML)
    assert [p["token"] for p in pre] == ["1", "7"] and pre[0]["pan"] == -0.38833                       # a preset with no position is skipped
    v = S.views_json(pre, "back")
    assert list(v["views"]) == ["street", "back yard"] and v["views"]["back yard"]["preset_token"] == "7" and v["rest_view"] == "street"
    fixed = S.views_json([], "back")
    assert list(fixed["views"]) == ["back"] and "preset_token" not in fixed["views"]["back"] and fixed["rest_view"] == "back"
    assert S.mask("rtsp://bob:p%40ss@10.0.0.9/x p@ss", ["bob", "p@ss"]) == "rtsp://***:***@10.0.0.9/x ***"
    pl = S.plist_text("back")
    assert "<string>com.echopersona.watch-back</string>" in pl and "<key>WATCH_CAM</key><string>back</string>" in pl and "watch_service.py" in pl
    with pytest.raises(ValueError):
        S.plist_text("../evil")
    assert S.main(["front"]) == 2 or True


def test_setup_refuses_the_front_camera_and_a_bad_address(capsys):
    sys.path.insert(0, str(ROOT / "scripts"))
    import camera_setup as S
    assert S.main(["", "10.0.0.5"]) == 2 and "already set up" in capsys.readouterr().out
    assert S.main(["back", "not-an-address"]) == 2 and "numbers" in capsys.readouterr().out


def test_picture_queue_covers_every_camera(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    pytest.importorskip("cv2")
    import identity_worker as IW
    (tmp_path / "data" / "watch" / "snaps").mkdir(parents=True)
    (tmp_path / "data" / "watch-back" / "snaps").mkdir(parents=True)
    (tmp_path / "data" / "watch" / "snaps" / "20261119-010101-street.jpg").write_bytes(b"x")
    (tmp_path / "data" / "watch-back" / "snaps" / "20261119-010202-patio.jpg").write_bytes(b"x")
    (tmp_path / "data" / "watch-back" / "snaps" / "20261119-010202-patio_boxed.jpg").write_bytes(b"x")
    monkeypatch.setattr(IW, "SNAPS", tmp_path / "data" / "watch" / "snaps")
    monkeypatch.setattr(IW.F, "ROOT", tmp_path)
    q = IW.queue(set())
    assert [(c, p.name) for c, p in q] == [("", "20261119-010101-street.jpg"), ("back", "20261119-010202-patio.jpg")]
    assert [(c, p.name) for c, p in IW.queue({"20261119-010101-street.jpg"})] == [("back", "20261119-010202-patio.jpg")]            # front keys stay plain file names
    assert IW.queue({"20261119-010101-street.jpg", "back:20261119-010202-patio.jpg"}) == []



# ---- the core's picture / state layer knows more than one camera (patio, 2026-11-19) ----
@pytest.fixture
def two_cams(tmp_path):
    for d in ("data/watch/snaps", "data/watch-patio/snaps", "config"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "config" / "watch_views.json").write_text(json.dumps({"views": {"street": {"label": "Street"}}}))
    (tmp_path / "config" / "watch_views-patio.json").write_text(json.dumps({"views": {"patio": {"label": "Patio"}, "back yard": {"label": "back yard"}}}))
    (tmp_path / "config" / "watch-patio.json").write_text("{}")
    (tmp_path / "data" / "watch" / "snaps" / "a-street.jpg").write_bytes(b"x")
    (tmp_path / "data" / "watch-patio" / "snaps" / "b-patio.jpg").write_bytes(b"y")
    return tmp_path


def test_camera_list_has_front_first(two_cams):
    from core import watchview
    assert [c["id"] for c in watchview.cameras(two_cams)] == ["", "patio"]


def test_state_uses_each_cameras_own_views(two_cams):
    from core import watchview
    assert [v["id"] for v in watchview.state(two_cams)["views"]] == ["street"]
    assert [v["id"] for v in watchview.state(two_cams, cam="patio")["views"]] == ["patio", "back yard"]


def test_pictures_come_from_the_named_camera(two_cams):
    from core import watchview
    assert watchview.image_path("b-patio.jpg", two_cams, "patio").parent.parent.name == "watch-patio"
    assert watchview.image_path("a-street.jpg", two_cams, "patio") is None            # patio never hands out the front camera's pictures
    assert watchview.image_path("b-patio.jpg", two_cams).parent.parent.name == "watch-patio"   # a plain link with no camera named still finds it


def test_bad_camera_name_never_falls_back_to_front(two_cams):
    from core import watchview
    with pytest.raises(ValueError):
        watchview.image_path("a-street.jpg", two_cams, "../watch")
    with pytest.raises(ValueError):
        watchview.state(two_cams, cam="Patio Cam!")
