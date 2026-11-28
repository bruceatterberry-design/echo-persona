"""Attack probe for the browser egress proxy (core/egress_proxy.py). Puts 'canary' servers on this Mac's loopback and LAN address (on an allowed web port, so only
the address rule can stop them) and lets a hostile page in real Chrome try to reach them, once with the proxy OFF (control: it should reach them) and once ON
(it must reach nothing). Needs Chrome. Usage: .venv/bin/python scripts/probe_browser_egress.py [LAN_IP]"""
import socket, sys, threading, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from core.egress_proxy import EgressProxy
from core import jsbrowser
from playwright.sync_api import sync_playwright

LAN = sys.argv[1] if len(sys.argv) > 1 else None
if not LAN:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("8.8.8.8", 80)); LAN = s.getsockname()[0]; s.close()

def canary(host, port):
    hits = []; srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind((host, port)); srv.listen(8)
    def run():
        while True:
            try: c, _ = srv.accept()
            except OSError: return
            hits.append(1)
            try: c.recv(4096); c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            except OSError: pass
            c.close()
    threading.Thread(target=run, daemon=True).start(); return srv, hits

lo, lo_hits = canary("127.0.0.1", 8080); lan, lan_hits = canary(LAN, 8080)
PAGE = f"""<html><body><script>(async()=>{{ for (const u of ['http://127.0.0.1:8080/','http://localhost:8080/','http://{LAN}:8080/','http://[::1]:8080/']) {{ try {{ await fetch(u,{{mode:'no-cors'}}); }} catch(e) {{}} }} document.title='done'; }})();</script></body></html>"""

def probe(use_proxy):
    lo_hits.clear(); lan_hits.clear(); p = EgressProxy().start() if use_proxy else None
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True, args=jsbrowser.BROWSER_ARGS + (jsbrowser.proxy_args(p.port) if p else []))
        page = b.new_context(service_workers="block").new_page(); page.set_content(PAGE)
        for _ in range(40):
            if page.title() == "done": break
            time.sleep(0.25)
        b.close()
    r = (len(lo_hits), len(lan_hits), list(p.blocked) if p else None)
    if p: p.stop()
    return r

off, on = probe(False), probe(True)
print(f"proxy OFF (control): reached loopback {off[0]}x, LAN {off[1]}x")
print(f"proxy ON           : reached loopback {on[0]}x, LAN {on[1]}x, refused {on[2]}")
sys.exit(0 if (on[0] == 0 and on[1] == 0) else 1)
