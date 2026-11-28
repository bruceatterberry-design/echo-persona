"""11-17 review: another website must not be able to open Echo's WebSocket (cross-site WebSocket hijacking)."""
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from core.config import PersonaConfig
from core.llm import EchoBackend
from core.server import create_app
from memory.store import MemoryStore


def _client(tmp_path):
    return TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))


def test_other_site_refused(tmp_path):
    c = _client(tmp_path)
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws?client=phone&user=owner", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()


def test_own_page_and_no_origin_allowed(tmp_path):
    c = _client(tmp_path)
    for h in ({"origin": "http://127.0.0.1:8765"}, {"origin": "http://localhost:8765"}, {}):
        with c.websocket_connect("/ws", headers=h) as ws:
            assert ws.receive_json()["type"]
