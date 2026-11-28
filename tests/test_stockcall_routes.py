"""Echo Link routes for the Meal Planner's store stock check: only listed stores, the owner only, approval first, one shared call agent."""
import pytest
from fastapi.testclient import TestClient

from echolink import app as A
from echolink import link as L
from echolink.callagent import CallAgent
from tests.test_echolink import Phone, link_phone, sign_in

ADMIN = {"x-echo-admin": "1"}
STORE = "+15555550100"
ITEMS = [{"item": "ground beef", "qty": "3 lb"}, {"item": "cornbread mix", "qty": "1 box"}]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "tailnet", lambda: {"name": "mac.example.ts.net", "ip": "100.1.2.3"})
    monkeypatch.setattr(L, "lan_addresses", lambda: ["192.168.0.10"])
    monkeypatch.setattr(CallAgent, "_run", lambda self, c: setattr(c, "state", "ended"))        # no real phone, ever
    link = L.Link(data=tmp_path / "el", now=lambda: 1_000_000.0)
    pub, adm = TestClient(A.public_app(link)), TestClient(A.admin_app(link))
    return link, pub, adm


def hdr(pub, phone, did):
    return {"Authorization": f"Bearer {sign_in(pub, phone, did).json()['session']}"}


def test_only_listed_stores_can_be_called_from_the_mac(env):
    _, _, adm = env
    ok = adm.post("/admin/stockcall/plan", headers=ADMIN, json={"number": "(270) 472-1426", "items": ITEMS})
    assert ok.status_code == 200
    j = ok.json()
    assert j["kind"] == "stock" and j["name"].startswith("Walmart Supercenter #106") and j["number"] == STORE
    assert j["opening"] == "Hello, I would like to know if you have ground beef and cornbread mix available at the store."
    assert [r["status"] for r in j["results"]] == ["unknown", "unknown"] and j["items"][0]["qty"] == "3 lb"
    assert adm.post("/admin/stockcall/plan", headers=ADMIN, json={"number": "+15555550100", "items": ITEMS}).status_code == 403   # not on the list
    assert adm.post("/admin/stockcall/plan", headers=ADMIN, json={"number": STORE, "items": []}).status_code == 400
    assert adm.post("/admin/stockcall/plan", json={"number": STORE, "items": ITEMS}).status_code == 403                           # no admin header


def test_a_call_needs_approval_and_only_stock_calls_are_reachable(env):
    _, _, adm = env
    cid = adm.post("/admin/stockcall/plan", headers=ADMIN, json={"number": STORE, "items": ITEMS}).json()["id"]
    assert adm.post(f"/admin/stockcall/{cid}/start", headers=ADMIN, json={}).status_code == 400
    assert adm.post(f"/admin/stockcall/{cid}/start", headers=ADMIN, json={"approved": True}).status_code == 200
    assert adm.get(f"/admin/stockcall/{cid}").json()["id"] == cid
    assert adm.post("/admin/stockcall/nope/start", headers=ADMIN, json={"approved": True}).status_code == 404
    assert adm.post(f"/admin/stockcall/{cid}/end", headers=ADMIN).json() == {"ending": cid}


def test_tablet_route_shares_the_agent_with_the_mac_and_only_listed_stores(env):
    link, pub, adm = env
    owner, loved_one = Phone("onn tablet"), Phone("Pixel Tablet")
    b, l = hdr(pub, owner, link_phone(link, pub, owner, "owner")), hdr(pub, loved_one, link_phone(link, pub, loved_one, "loved_one"))
    assert pub.post("/v1/echocall/stock/plan", headers=b, json={"number": "+15555550100", "items": ITEMS}).status_code == 403
    cid = pub.post("/v1/echocall/stock/plan", headers=b, json={"number": STORE, "items": ITEMS}).json()["id"]
    assert adm.get(f"/admin/stockcall/{cid}").json()["id"] == cid               # one agent: the Mac sees what the tablet planned
    assert pub.post(f"/v1/echocall/{cid}/start", headers=b, json={"approved": True}).status_code == 200


# ---- the core's side: a plugin may only ask for numbers its manifest lists, and only while it is loaded -------------------------------
def test_manifest_phone_numbers_are_validated():
    from core import plugins
    m = plugins.valid_manifest({"id": "meal-planner", "name": "X", "tools": [{"name": "meals", "description": "d"}], "phone": {"numbers": ["+15555550100", "555-555-0100", "+1", 5]}}, "meal-planner")
    assert m["phone"] == ["+15555550100"]
    assert plugins.valid_manifest({"id": "meal-planner", "name": "X", "tools": [{"name": "meals", "description": "d"}]}, "meal-planner")["phone"] == []


class _Resp:
    def __init__(self, j, code=200): self.j, self.status_code = j, code
    def json(self): return self.j


def test_core_proxy_guards(tmp_path, monkeypatch):
    import httpx
    from core import plugins
    from core.config import PersonaConfig
    from core.llm import EchoBackend
    from core.server import create_app
    from memory.store import MemoryStore
    seen = []

    class FakeClient:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def request(self, method, url, json=None, headers=None):
            seen.append((method, url, json, headers))
            return _Resp({"id": "a1b2c3d4e5f6", "kind": "stock", "opening": "Hello"})
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(plugins, "_loaded", lambda: {"meal-planner": {}})
    monkeypatch.setattr(plugins, "phone_numbers", lambda pid: ["+15555550100"] if pid == "meal-planner" else [])
    client = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    H = {"x-echo-admin": "1"}
    body = {"number": "+15555550100", "items": [{"item": "milk", "qty": "1 gal"}]}
    assert client.post("/api/plugins/meal-planner/phone/plan", json=body).status_code == 403                        # no admin header
    assert client.post("/api/plugins/dice-roller/phone/plan", headers=H, json=body).status_code == 403              # not loaded / no numbers
    assert client.post("/api/plugins/meal-planner/phone/plan", headers=H, json=dict(body, number="+15555550100")).status_code == 403
    ok = client.post("/api/plugins/meal-planner/phone/plan", headers=H, json=body)
    assert ok.status_code == 200 and seen[-1][1] == "http://127.0.0.1:8772/admin/stockcall/plan" and seen[-1][3] == {"x-echo-admin": "1"}
    assert client.post("/api/plugins/meal-planner/phone/a1b2c3d4e5f6/start", headers=H, json={}).status_code == 200
    assert seen[-1][2] == {"approved": True} and seen[-1][1].endswith("/admin/stockcall/a1b2c3d4e5f6/start")
    assert client.post("/api/plugins/meal-planner/phone/not-an-id/start", headers=H, json={}).status_code == 403
    assert client.post("/api/plugins/meal-planner/phone/a1b2c3d4e5f6/delete", headers=H, json={}).status_code == 403   # only start / end
    assert client.get("/api/plugins/meal-planner/phone/a1b2c3d4e5f6", headers=H).status_code == 200


def test_loved_one_may_place_a_store_stock_check_and_nothing_else(env):
    """the owner approved it (2026-11-25): her tablet can do the Meal Planner's store check on his phone line; every other call and every text stays his."""
    link, pub, adm = env
    owner, loved_one = Phone("onn tablet"), Phone("Pixel Tablet")
    b, l = hdr(pub, owner, link_phone(link, pub, owner, "owner")), hdr(pub, loved_one, link_phone(link, pub, loved_one, "loved_one"))
    r = pub.post("/v1/echocall/stock/plan", headers=l, json={"number": STORE, "items": ITEMS})
    assert r.status_code == 200 and r.json()["kind"] == "stock"
    cid = r.json()["id"]
    assert pub.post("/v1/echocall/stock/plan", headers=l, json={"number": "+15555550100", "items": ITEMS}).status_code == 403          # only the approved store
    assert pub.post(f"/v1/echocall/{cid}/start", headers=l, json={"approved": True}).status_code == 200
    assert pub.get(f"/v1/echocall/{cid}", headers=l).status_code == 200 and pub.post(f"/v1/echocall/{cid}/end", headers=l).status_code == 200
    # nothing else of the owner's phone is hers
    assert pub.post("/v1/echocall/plan", headers=l, json={"name": "Someone", "number": STORE, "request": "hi"}).status_code == 403
    normal = pub.post("/v1/echocall/plan", headers=b, json={"name": "Someone", "number": STORE, "request": "ask if open"}).json()["id"]
    for method, path in (("get", f"/v1/echocall/{normal}"), ("post", f"/v1/echocall/{normal}/start"), ("post", f"/v1/echocall/{normal}/end")):
        kw = {"json": {"approved": True}} if path.endswith("start") else {}
        assert getattr(pub, method)(path, headers=l, **kw).status_code == 403, path                                                       # a call the owner planned is not hers to start or watch
    assert pub.post("/v1/phone/text", headers=l, json={"name": "x", "number": STORE, "body": "hi", "approved": True}).status_code == 403
    assert pub.post("/v1/echocall/stock/plan", json={"number": STORE, "items": ITEMS}).status_code in (401, 403)                        # and nobody without a session
