"""the owner-only plugins (Echo Accumulator, 2026-11-25): hidden from other tablets' plugin lists and refused if asked for; only the owner's tablet and voice can set up onboarding."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from echolink import app as A
from echolink import link as L
from tests.test_echolink import Phone, link_phone, sign_in


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "tailnet", lambda: {"name": "mac.example.ts.net", "ip": "100.1.2.3"})
    monkeypatch.setattr(L, "lan_addresses", lambda: ["192.168.0.10"])
    feat = tmp_path / "feat.json"
    feat.write_text(json.dumps({"users": {"loved_one": {"on": ["newtricks"]}}}))
    monkeypatch.setattr(A, "FEATURES_FILE", feat)
    seen = []

    class R:
        status_code = 200
        headers = {"content-type": "application/json"}
        def __init__(s, body): s._b = body; s.content = json.dumps(body).encode()
        def json(s): return s._b

    def fake(method, url, **kw):
        seen.append((method, url))
        if url.endswith("/api/plugins"):
            return R({"running": [{"id": "meal-planner"}, {"id": "echo-accumulator"}], "available": [{"id": "wellbeing"}, {"id": "echo-accumulator"}], "max_loaded": 3})
        return R({"ok": True, "result": "x"})
    monkeypatch.setattr(httpx, "request", fake)
    link = L.Link(data=tmp_path / "el", now=lambda: 1_000_000.0)
    pub = TestClient(A.public_app(link))
    owner, loved_one = Phone("onn tablet"), Phone("Pixel Tablet")
    def hdr(ph, user):
        return {"Authorization": f"Bearer {sign_in(pub, ph, link_phone(link, pub, ph, user)).json()['session']}"}
    return pub, hdr(owner, "owner"), hdr(loved_one, "loved_one"), seen


def ids(j):
    return {k: [p["id"] for p in v] for k, v in j.items() if isinstance(v, list)}


def test_loved_one_never_sees_the_echo_accumulator_in_her_plugin_list_and_owner_does(env):
    pub, b, l, _ = env
    assert ids(pub.get("/v1/plugins", headers=b.copy()).json()) == {"running": ["meal-planner", "echo-accumulator"], "available": ["wellbeing", "echo-accumulator"]}
    assert ids(pub.get("/v1/plugins", headers=l).json()) == {"running": ["meal-planner"], "available": ["wellbeing"]}


def test_every_request_for_it_from_another_tablet_is_refused_and_never_reaches_the_core(env):
    pub, b, l, seen = env
    n0 = len(seen)
    for method, path, kw in [("get", "/v1/plugins/echo-accumulator/ui/index.html", {}), ("post", "/v1/plugins/echo-accumulator/call", {"json": {"tool": "status", "args": {}}}),
                             ("get", "/v1/plugins/echo-accumulator/store", {}), ("put", "/v1/plugins/echo-accumulator/store/k", {"json": {"value": 1}}),
                             ("get", "/v1/plugins/echo-accumulator/secrets", {}), ("post", "/v1/plugins/echo-accumulator/load", {}), ("post", "/v1/plugins/echo-accumulator/offload", {})]:
        r = getattr(pub, method)(path, headers=l, **kw)
        assert r.status_code == 404, (method, path, r.status_code)
    assert len(seen) == n0                                                                  # none of it was forwarded
    assert pub.post("/v1/plugins/echo-accumulator/call", headers=b, json={"tool": "status", "args": {}}).status_code == 200      # the owner's tablet is unchanged
    assert pub.post("/v1/plugins/meal-planner/call", headers=l, json={"tool": "meals", "args": {}}).status_code == 200            # her other plugins are too


def test_loved_one_cannot_start_or_change_onboarding_by_speaking_either(tmp_path, monkeypatch):
    from core import accumulator as ACC
    from core.config import PersonaConfig
    from core.llm import EchoBackend
    from core.server import create_app
    from memory.store import MemoryStore
    monkeypatch.setattr(ACC, "VOICE_REQUIRED_DEFAULT", 0)
    (tmp_path / "ds").mkdir()
    client = TestClient(create_app(PersonaConfig(dataset_root=str(tmp_path / "ds")), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))

    def talk(ws, text):
        ws.send_json({"text": text})
        out = []
        while True:
            m = ws.receive_json(); out.append(m)
            if m.get("type") == "state" and m.get("state") == "idle":
                return next(x["text"] for x in out if x.get("type") == "reply")
    key = {"x-echolink-key": client.app.state.phone_key}
    with client.websocket_connect("/ws") as ws:                                              # the Mac window / the owner
        ws.receive_json()
        assert "added Sam" in talk(ws, "add a subject named Sam")
    with client.websocket_connect("/ws?client=phone&user=loved_one", headers=key) as ws:          # the loved one's tablet
        ws.receive_json()
        for cmd in ("add a subject named Pat", "start the Echo interview for Sam", "open the voice trainer for Sam", "go on without voice training for Sam",
                    "I understand, add to the original: start the Echo interview for Sam"):
            assert talk(ws, cmd) == "The Echo Accumulator is set up from the owner's tablet.", cmd
    snap = client.get("/api/accumulator/snapshot").json()                                    # nothing she said changed anything
    assert [x["subject"]["name"] for x in snap["subjects"]] == ["the owner", "Sam"] and snap["active"] is None and snap["audit"] == []     # no "Pat", no interview, no log entry
