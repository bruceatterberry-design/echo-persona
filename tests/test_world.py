"""The menu data (echolink/world.py) and its endpoints: read-only views, each gated by the device's feature list."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

import echolink.app as A
import echolink.link as L
import echolink.world as W
from tests.test_echolink import Phone, link_phone

MEM = [
    {"id": 1, "content": "The blue canoe is stored in the rafters.", "kind": "memory", "status": "confirmed", "updated": 5, "people": "", "place": "shed"},
    {"id": 2, "content": "the loved one teaches in Riverside.", "kind": "memory", "status": "confirmed", "updated": 9, "people": "the loved one", "place": ""},
    {"id": 3, "content": "A long document passage.", "kind": "knowledge", "status": "inferred", "updated": 99},
    {"id": 4, "content": "Hidden thing.", "kind": "memory", "status": "confirmed", "updated": 100, "hidden": 1},
]


def test_memories_newest_first_search_and_hidden():
    r = W.memories(MEM)
    assert [m["id"] for m in r] == [2, 1]                                    # knowledge passages and hidden memories never listed
    assert [m["id"] for m in W.memories(MEM, "canoe")] == [1]
    assert [m["id"] for m in W.memories(MEM, "loved_one teaches")] == [2]          # every word must match
    assert W.memories(MEM, "zzz") == [] and len(W.memories(MEM, limit=1)) == 1
    assert len(W.memories([{"id": i, "content": "x" * 900, "updated": i} for i in range(5)])[0]["text"]) <= 400


@pytest.fixture
def proposals(tmp_path):
    db = tmp_path / "proposals.sqlite"
    c = sqlite3.connect(db)
    c.executescript("""CREATE TABLE proposals (proposal_id TEXT, kind TEXT, proposed_change TEXT, reason TEXT, weighted REAL, protected INT,
        status TEXT, received REAL, decided REAL, decided_by TEXT);
        CREATE TABLE lean_flags (proposal_id TEXT PRIMARY KEY, findings TEXT, at REAL);""")
    c.executemany("INSERT INTO proposals VALUES (?,?,?,?,?,?,?,?,?,?)", [
        ("p1", "association", "Two photos from the same day.", "why", 0.7, 0, "pending", 10, None, None),
        ("p2", "insight", "Echo can be gentle.", "", 0.8, 0, "pending", 20, None, None),
        ("p3", "association", "A pattern of Milo.", "", 0.8, 0, "applied", 5, 30, "echo"),
        ("p4", "association", "Rejected one.", "", 0.8, 0, "rejected", 6, 31, "echo")])
    c.execute("INSERT INTO lean_flags VALUES ('p1', 'dates differ by 1 day', 1)")
    c.commit()
    c.close()
    return db


def test_discoveries_lists_pending_held_and_learned(proposals):
    d = W.discoveries(proposals)
    assert [p["id"] for p in d["pending"]] == ["p2", "p1"] and d["pending"][1]["held"] == "dates differ by 1 day" and d["pending"][0]["held"] == ""
    assert [x["id"] for x in d["learned"]] == ["p3"]
    assert W.discoveries(proposals.parent / "missing.sqlite") == {"pending": [], "learned": []}      # no database yet: empty, not an error


def test_decide_goes_through_the_bridge_and_refuses_bad_input():
    calls = []

    class R:
        status_code = 200

        def json(self):
            return {"status": "approved"}
    out = W.decide("p1", "approve", post=lambda url, **k: calls.append((url, k)) or R())
    assert out == {"status": "approved"} and calls[0][0].endswith("/dreams/p1/approve")
    for bad in (("p1", "delete"), ("", "approve"), ("a/b", "approve"), ("x" * 90, "approve")):
        with pytest.raises(ValueError):
            W.decide(*bad)

    class Bad(R):
        status_code = 409
    with pytest.raises(ValueError):
        W.decide("p1", "approve", post=lambda *a, **k: Bad())


def test_notifications_by_person(proposals):
    disc = W.discoveries(proposals)
    goals = [{"id": 1, "status": "open", "who": "loved_one", "phrase": "waiting on the IEP meeting"}, {"id": 2, "status": "done", "who": "owner", "phrase": "old"},
             {"id": 3, "status": "open", "who": "owner", "phrase": "sanding the fence"}]
    b = W.notifications("owner", disc, goals)
    assert b["count"] == 3 and [i["kind"] for i in b["items"]] == ["approval", "held", "goal"]
    l = W.notifications("loved_one", {}, goals)
    assert l["count"] == 1 and l["items"][0]["detail"].startswith("waiting on the IEP")       # the loved one never sees the owner's dreams or goals


def test_world_keeps_only_this_persons_open_goals():
    goals = [{"id": 1, "status": "open", "who": "loved_one", "phrase": "a", "kind": "waiting"}, {"id": 2, "status": "open", "who": "owner", "phrase": "b", "kind": "project"}]
    w = W.world({"temp": 70}, {"items": [{"id": i} for i in range(12)]}, goals, "owner")
    assert len(w["photos"]) == 8 and [g["id"] for g in w["keeping"]] == [2] and w["weather"] == {"temp": 70} and w["state"]["tower"] == "unknown"


# ---- the endpoints, with the feature gate ----
@pytest.fixture
def env(tmp_path, monkeypatch, proposals):
    monkeypatch.setattr(L, "tailnet", lambda: {"name": "mac.example.ts.net", "ip": "100.1.2.3"})
    monkeypatch.setattr(L, "lan_addresses", lambda: ["192.168.0.10"])
    monkeypatch.setattr(A, "FEATURES_FILE", tmp_path / "feat.json")
    monkeypatch.setattr(W, "PROPOSALS", proposals)
    monkeypatch.setattr(W, "CLEARED", tmp_path / "notifications_cleared.json")     # never read the real list of notifications the owner cleared on his tablet

    class Resp:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self): pass
        def json(self): return self.data

    def fake_get(url, **k):
        return Resp(MEM if url.endswith("/api/memory") else {"goals": [{"id": 3, "status": "open", "who": "owner", "phrase": "sanding the fence"}]})
    monkeypatch.setattr(A.httpx, "get", fake_get)
    link = L.Link(data=tmp_path / "el", now=lambda: 1_000_000.0)
    pub, adm = TestClient(A.public_app(link)), TestClient(A.admin_app(link))
    owner, loved_one = Phone("onn tablet"), Phone("Pixel Tablet")
    bid, lid = link_phone(link, pub, owner, "owner"), link_phone(link, pub, loved_one, "loved_one")

    def hdr(ph, did):
        c = pub.post("/v1/auth/challenge", json={"device_id": did}).json()["challenge"]
        s = pub.post("/v1/auth/session", json={"device_id": did, "challenge": c, "sig": ph.sign(L.auth_message(did, c))})
        return {"Authorization": f"Bearer {s.json()['session']}"}
    return pub, adm, hdr(owner, bid), hdr(loved_one, lid)


def test_endpoints_for_owner(env):
    pub, _adm, hb, _hl = env
    assert [m["id"] for m in pub.get("/v1/memories?q=canoe", headers=hb).json()["memories"]] == [1]
    d = pub.get("/v1/discoveries", headers=hb).json()
    assert [p["id"] for p in d["pending"]] == ["p2", "p1"]
    n = pub.get("/v1/notifications", headers=hb).json()
    assert n["count"] == 3
    assert pub.post("/v1/discoveries/p1/delete", headers=hb).status_code == 400


def test_loved_one_cannot_reach_ownerss_menus_even_with_the_address(env):
    pub, _adm, _hb, hl = env
    for path in ("/v1/memories", "/v1/discoveries"):
        assert pub.get(path, headers=hl).status_code == 403          # not in her feature list: refused on the Mac, not just hidden in the app
    assert pub.post("/v1/discoveries/p1/approve", headers=hl).status_code == 403
    assert pub.get("/v1/notifications", headers=hl).json()["count"] == 0       # her own feed: no dreams, and the owner's goal is not hers
    assert pub.get("/v1/world", headers=hl).status_code == 200


def test_switching_a_feature_off_closes_its_endpoint_on_that_tablet_only(env):
    pub, adm, hb, hl = env
    adm.post("/admin/features", headers={"x-echo-admin": "1"}, json={"scope": "user", "who": "owner", "feature": "memories", "state": "off"})
    assert pub.get("/v1/memories", headers=hb).status_code == 403
    assert pub.get("/v1/world", headers=hl).status_code == 200 and pub.get("/v1/discoveries", headers=hb).status_code == 200


def test_unauthenticated_is_refused(env):
    pub = env[0]
    for path in ("/v1/memories", "/v1/discoveries", "/v1/notifications", "/v1/world"):
        assert pub.get(path).status_code in (401, 403)


def test_clear_notifications_hides_then_new_ones_show(tmp_path, proposals):
    path = tmp_path / "cleared.json"
    goals = [{"id": 1, "status": "open", "who": "owner", "phrase": "call the vet"}]
    first = W.notifications("owner", {}, goals, cleared=W.cleared_ids("owner", path))
    assert first["count"] == 1
    assert W.clear_all("owner", [i["id"] for i in first["items"]], path) == 1
    assert W.notifications("owner", {}, goals, cleared=W.cleared_ids("owner", path))["count"] == 0
    goals.append({"id": 2, "status": "open", "who": "owner", "phrase": "water the plants"})
    again = W.notifications("owner", {}, goals, cleared=W.cleared_ids("owner", path))
    assert [i["id"] for i in again["items"]] == ["goal:2"]              # only the new one
    assert W.cleared_ids("loved_one", path) == set()                         # per person
