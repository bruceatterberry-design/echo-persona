"""The hub helper must fail soft: any problem means None, and the caller works locally."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from core.hubhelper import HubHelper


def serve(reply, status=200):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            b = json.dumps(reply).encode()
            self.send_response(status); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        def do_GET(self):
            b = json.dumps({"nodes": {"tower": {"label": "T", "enabled": True, "up": True, "last_tps": 9.0}}}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_port}"


def make(tmp_path, **cfg):
    p = tmp_path / "hub.json"; p.write_text(json.dumps(cfg))
    return HubHelper(p)


def test_answer(tmp_path):
    s, url = serve({"choices": [{"message": {"content": "def f(): pass"}}]})
    h = make(tmp_path, url=url)
    assert h.ask("write f") == "def f(): pass" and h.stats["ok"] == 1
    assert h.status()["nodes"]["tower"]["up"]
    s.shutdown()


def test_hub_down_returns_none(tmp_path):
    h = make(tmp_path, url="http://127.0.0.1:9", timeout_s=2)
    assert h.ask("x") is None and h.stats["failed"] == 1 and h.status()["hub_up"] is False


def test_disabled_and_bad_mode(tmp_path):
    assert make(tmp_path, enabled=False).ask("x") is None
    assert make(tmp_path).ask("x", mode="evil") is None
    assert make(tmp_path).ask("   ") is None


def test_empty_answer_is_none(tmp_path):
    s, url = serve({"choices": [{"message": {"content": ""}}]})
    assert make(tmp_path, url=url).ask("x") is None
    s.shutdown()
