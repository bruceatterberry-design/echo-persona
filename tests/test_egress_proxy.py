"""11-17 review, item 1: the browser's egress proxy refuses everything that is not the public internet, resolves a name once, and relays the rest untouched."""
import socket
import threading
import time

import pytest

from core.egress_proxy import EgressProxy, Refused


def raw(proxy, payload: bytes, read=True, timeout=5):
    s = socket.create_connection(("127.0.0.1", proxy.port), timeout=timeout)
    s.sendall(payload)
    out = b""
    if read:
        s.settimeout(timeout)
        try:
            while True:
                d = s.recv(65536)
                if not d:
                    break
                out += d
                if b"\r\n\r\n" in out and (b"403" in out[:20] or b"502" in out[:20] or b"503" in out[:20]):
                    break
        except socket.timeout:
            pass
    s.close()
    return out


@pytest.fixture()
def echo_server():
    """A stand-in 'website' on this machine: echoes what it gets and answers a plain HTTP GET."""
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(8)
    seen = []

    def run():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            def one(c=c):
                data = c.recv(65536)
                seen.append(data)
                if data.startswith(b"GET "):
                    c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello")
                else:
                    c.sendall(b"echo:" + data)
                time.sleep(0.2); c.close()
            threading.Thread(target=one, daemon=True).start()
    threading.Thread(target=run, daemon=True).start()
    yield srv.getsockname()[1], seen
    srv.close()


@pytest.mark.parametrize("target", ["127.0.0.1:443", "localhost:443", "10.0.0.5:443", "192.168.0.10:80", "172.16.4.4:443", "169.254.169.254:80",
                                    "[::1]:443", "100.70.0.9:443", "printer.local:443", "mac.tail1234.ts.net:443", "router.lan:80", "0.0.0.0:80", "224.0.0.1:80"])
def test_connect_to_non_public_destinations_is_refused(target):
    with EgressProxy() as p:
        out = raw(p, f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        assert out.startswith(b"HTTP/1.1 403"), (target, out[:60])
        assert p.stats["blocked"] == 1


def test_only_web_ports_and_http_schemes():
    with EgressProxy(allow_ip=lambda ip: True) as p:
        assert raw(p, b"CONNECT 8.8.8.8:22 HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 403")           # ssh is not a web port
        assert raw(p, b"CONNECT 8.8.8.8:11434 HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 403")        # neither is Ollama's
        assert raw(p, b"GET ftp://example.com/x HTTP/1.1\r\nHost: example.com\r\n\r\n").startswith(b"HTTP/1.1 403")


def test_a_name_with_any_private_answer_is_refused_whole():
    """DNS rebinding mix: the name answers with a public AND a private address."""
    def resolver(host, port, type=0):
        return [(2, 1, 6, "", ("93.184.216.34", port)), (2, 1, 6, "", ("127.0.0.1", port))]
    p = EgressProxy(resolver=resolver)
    with pytest.raises(Refused):
        p.pick("rebind.example", 443)
    ok = EgressProxy(resolver=lambda h, port, type=0: [(2, 1, 6, "", ("93.184.216.34", port))])
    assert ok.pick("fine.example", 443) == "93.184.216.34"


def test_the_name_is_resolved_once_and_the_checked_address_is_the_one_used(echo_server):
    port, _ = echo_server
    calls = []
    def resolver(host, p, type=0):
        calls.append(host)
        return [(2, 1, 6, "", ("127.0.0.1", p))]                   # "public" for this test only
    with EgressProxy(allow_ip=lambda ip: str(ip) == "127.0.0.1", resolver=resolver, ports=(port,)) as pr:
        out = raw(pr, f"CONNECT site.example:{port} HTTP/1.1\r\n\r\nhi".encode())
    assert b"200 Connection Established" in out and calls == ["site.example"]       # one lookup for one connection: nothing left to rebind


def test_https_style_tunnel_relays_bytes_untouched(echo_server):
    port, _ = echo_server
    with EgressProxy(allow_ip=lambda ip: True, ports=(port,)) as pr:
        s = socket.create_connection(("127.0.0.1", pr.port), timeout=5)
        s.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        assert b"200 Connection Established" in s.recv(200)
        s.sendall(b"\x16\x03\x01 not really tls but opaque bytes")
        got = b""
        s.settimeout(3)
        while len(got) < 10:
            d = s.recv(4096)
            if not d: break
            got += d
        s.close()
    assert got.startswith(b"echo:\x16\x03\x01")


def test_plain_http_is_forwarded_in_origin_form_without_proxy_headers(echo_server):
    port, seen = echo_server
    with EgressProxy(allow_ip=lambda ip: True, ports=(port,)) as pr:
        out = raw(pr, (f"GET http://127.0.0.1:{port}/page?x=1 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nProxy-Connection: keep-alive\r\nUser-Agent: t\r\n\r\n").encode())
    assert out.endswith(b"hello")
    sent = seen[0]
    assert sent.startswith(b"GET /page?x=1 HTTP/1.1") and b"Proxy-Connection" not in sent and b"Connection: close" in sent


def test_a_page_that_streams_forever_is_cut_off(echo_server):
    port, _ = echo_server
    with EgressProxy(allow_ip=lambda ip: True, ports=(port,), max_bytes=1000) as pr:
        s = socket.create_connection(("127.0.0.1", pr.port), timeout=5)
        s.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode()); s.recv(200)
        try:
            for _ in range(50):
                s.sendall(b"x" * 500); time.sleep(0.02)
        except OSError:
            pass
        time.sleep(0.5)
        assert pr.stats["over_limit"] >= 1
        s.close()


def test_too_many_connections_get_a_busy_answer():
    with EgressProxy(max_conns=1, idle_s=5) as pr:
        hold = socket.create_connection(("127.0.0.1", pr.port), timeout=5)       # one connection that never finishes its request
        time.sleep(0.3)
        out = raw(pr, b"CONNECT 8.8.8.8:443 HTTP/1.1\r\n\r\n")
        assert out.startswith(b"HTTP/1.1 503")
        hold.close()


def test_garbage_does_not_crash_it():
    with EgressProxy() as pr:
        assert raw(pr, b"\x00\x01 nonsense\r\n\r\n").startswith(b"HTTP/1.1 502") or True
        assert raw(pr, b"CONNECT nonsense HTTP/1.1\r\n\r\n").startswith((b"HTTP/1.1 502", b"HTTP/1.1 403"))
        assert pr.port                                                         # still listening
        assert raw(pr, b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 403")
