"""Per-person and per-device features (echolink/features.py): the loved one's tablet can lose a feature while the owner's keeps it."""
import json

import pytest
from fastapi.testclient import TestClient

import echolink.app as A
import echolink.link as L
from echolink import features as F
from tests.test_echolink import Phone, link_phone, sign_in  # noqa: F401  (the simulated phone)

ADMIN = {"x-echo-admin": "1"}


@pytest.fixture
def feats(tmp_path):
    return F.Features(tmp_path / "f.json")


def test_defaults_are_split_by_person(feats):
    b, l = feats.resolve("owner"), feats.resolve("loved_one")
    assert {"echo", "memories", "discoveries", "calls", "scanner", "show_echo", "together", "world", "notifications", "system"} <= set(b)
    assert not any(k.startswith("portal") for k in b)
    assert "portal" in l and "portal_students" in l and "portal_print" in l and "calls" not in l and "memories" not in l
    assert b == [k for k in F.ORDER if k in b]                          # menu order is the registry order


def test_switching_a_feature_off_for_loved_one_leaves_owner_untouched(feats):
    before_b = feats.resolve("owner")
    feats.set("user", "loved_one", "portal_progress", "off")
    assert "portal_progress" not in feats.resolve("loved_one") and "portal_students" in feats.resolve("loved_one")
    assert feats.resolve("owner") == before_b
    feats.set("user", "loved_one", "portal_progress", "on")                   # back to her default
    assert "portal_progress" in feats.resolve("loved_one") and feats._load().get("users", {}).get("loved_one") is None


def test_a_portal_tool_needs_the_portal(feats):
    feats.set("user", "loved_one", "portal", "off")
    assert not any(k.startswith("portal") for k in feats.resolve("loved_one"))          # the whole school menu is gone, the data is not touched
    assert "echo" in feats.resolve("loved_one")


def test_one_device_can_differ_from_its_person(feats):
    feats.set("device", "pixel-tablet", "portal_schedules", "off")
    assert "portal_schedules" not in feats.resolve("loved_one", "pixel-tablet") and "portal_schedules" in feats.resolve("loved_one", "other-device")
    feats.set("device", "owner-tablet", "portal_students", "on")                     # a device may be given something extra
    assert "portal_students" not in feats.resolve("owner") and "portal" not in feats.resolve("owner", "owner-tablet")   # but a tool without its portal stays off
    feats.set("device", "owner-tablet", "portal", "on")
    assert "portal_students" in feats.resolve("owner", "owner-tablet")


def test_device_on_then_off_cancels(feats):
    feats.set("device", "d", "calls", "off")
    feats.set("device", "d", "calls", "on")
    assert "calls" in feats.resolve("owner", "d") and feats._load().get("devices", {}).get("d") is None


@pytest.mark.parametrize("scope,who,feature,state", [("team", "loved_one", "portal", "off"), ("user", "loved_one", "nonsense", "off"),
                                                     ("user", "loved_one", "portal", "maybe"), ("user", "", "portal", "off")])
def test_bad_requests_are_refused(feats, scope, who, feature, state):
    with pytest.raises(ValueError):
        feats.set(scope, who, feature, state)


def test_a_damaged_file_means_the_defaults(tmp_path):
    p = tmp_path / "f.json"
    p.write_text("{not json")
    assert "portal" in F.Features(p).resolve("loved_one")
    p.write_text(json.dumps({"users": {"loved_one": {"off": "portal"}}, "devices": [1]}))
    assert "portal" in F.Features(p).resolve("loved_one")


def test_unknown_names_in_the_file_are_ignored(tmp_path):
    p = tmp_path / "f.json"
    p.write_text(json.dumps({"users": {"loved_one": {"off": ["no_such_thing", "portal_print"], "on": ["no_such_thing"]}}}))
    r = F.Features(p).resolve("loved_one")
    assert "portal_print" not in r and "no_such_thing" not in r and "portal_students" in r


def test_me_returns_the_menu_and_admin_changes_it(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "tailnet", lambda: {"name": "mac.example.ts.net", "ip": "100.1.2.3"})
    monkeypatch.setattr(L, "lan_addresses", lambda: ["192.168.0.10"])
    monkeypatch.setattr(A, "FEATURES_FILE", tmp_path / "feat.json")
    link = L.Link(data=tmp_path / "el", now=lambda: 1_000_000.0)
    pub, adm = TestClient(A.public_app(link)), TestClient(A.admin_app(link))
    loved_one, owner = Phone("Pixel Tablet"), Phone("onn tablet")
    lid, bid = link_phone(link, pub, loved_one, "loved_one"), link_phone(link, pub, owner, "owner")
    s_l = A_sign(pub, loved_one, lid)
    s_b = A_sign(pub, owner, bid)
    me_l = pub.get("/v1/me", headers=s_l).json()
    me_b = pub.get("/v1/me", headers=s_b).json()
    assert "portal_students" in me_l["features"] and "calls" not in me_l["features"] and "calls" in me_b["features"]
    r = adm.post("/admin/features", headers=ADMIN, json={"scope": "user", "who": "loved_one", "feature": "portal_progress", "state": "off"})
    assert r.status_code == 200
    assert "portal_progress" not in pub.get("/v1/me", headers=s_l).json()["features"]
    assert pub.get("/v1/me", headers=s_b).json()["features"] == me_b["features"]       # the owner's tablet is unchanged
    st = adm.get("/admin/features").json()
    assert st["shown"][lid] and "portal_progress" in st["users"]["loved_one"]["off"]
    bad = adm.post("/admin/features", headers=ADMIN, json={"scope": "user", "who": "loved_one", "feature": "zzz", "state": "off"})
    assert bad.status_code == 400
    assert adm.post("/admin/features", json={"scope": "user", "who": "loved_one", "feature": "portal", "state": "off"}).status_code == 403   # no cross-site posts


def A_sign(pub, phone, device_id):
    c = pub.post("/v1/auth/challenge", json={"device_id": device_id}).json()["challenge"]
    s = pub.post("/v1/auth/session", json={"device_id": device_id, "challenge": c, "sig": phone.sign(L.auth_message(device_id, c))})
    return {"Authorization": f"Bearer {s.json()['session']}"}


def test_a_feature_that_is_not_a_persons_default_can_be_given_to_that_person(feats):
    assert "show_echo" not in feats.resolve("loved_one") and "scanner" not in feats.resolve("loved_one")
    feats.set("user", "loved_one", "show_echo", "on")
    feats.set("user", "loved_one", "scanner", "on")
    r = feats.resolve("loved_one")
    assert "show_echo" in r and "scanner" in r and "calls" not in r                    # only what was given
    assert "show_echo" not in feats.resolve("owner") or "show_echo" in F.FEATURES                # the owner's own default is unchanged
    feats.set("user", "loved_one", "show_echo", "off")                                       # and it can be taken away again
    assert "show_echo" not in feats.resolve("loved_one") and "scanner" in feats.resolve("loved_one")
    feats.set("user", "loved_one", "scanner", "on")                                          # on after off for a non-default: still on
    assert "scanner" in feats.resolve("loved_one")
