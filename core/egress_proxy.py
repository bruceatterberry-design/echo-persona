"""A small filtering proxy for the headless browser (11-17 review, item 1: the check-to-use gap).

Before, core/jsbrowser.py checked a site name once and then let Chrome look the name up and connect by itself, so a hostile page could answer the check with a
public address and Chrome with a private one (DNS rebinding), and WebSocket/WebRTC traffic never passed the check at all. With this proxy Chrome is told to
send EVERYTHING through it and not to resolve names itself:
  - the proxy resolves the name ONCE, requires EVERY address it got to be on the public internet (core/web.ip_is_public, the same rule the page reader uses),
    and connects to that exact checked address, so there is nothing left to rebind;
  - loopback, private, link-local (169.254...), Tailscale/CGNAT, multicast and names like *.local / *.lan / *.ts.net are refused;
  - only the ordinary web ports (80, 443, 8080, 8443);
  - HTTPS passes through as an untouched TLS tunnel (CONNECT): nothing is decrypted or changed;
  - limits: connections at once, an idle timeout, and a total byte cap per proxy (one page render), so a hostile page cannot stream forever.
It listens on 127.0.0.1 only and lives for one page. Standard library only.
"""
from __future__ import annotations

import ipaddress
import logging
import selectors
import socket
import threading
import time
from urllib.parse import urlsplit

from core import web

log = logging.getLogger("echo.egress")
ALLOWED_PORTS = (80, 443, 8080, 8443)
MAX_HEAD = 16384
HOP = {b"proxy-connection", b"proxy-authorization", b"connection", b"keep-alive", b"te", b"trailer", b"upgrade", b"transfer-encoding-x"}


class Refused(Exception):
    """A destination the proxy will not connect to. The text is ours and safe to log."""


def _literal(host: str):
    try:
        return ipaddress.ip_address(host.strip("[]").split("%")[0])
    except ValueError:
        return None


class EgressProxy:
    def __init__(self, allow_ip=None, resolver=None, ports=ALLOWED_PORTS, max_conns: int = 64, idle_s: float = 30.0,
                 max_bytes: int = 150_000_000, connect_timeout: float = 10.0):
        self.allow_ip = allow_ip or web.ip_is_public
        self.resolver = resolver or socket.getaddrinfo
        self.ports, self.max_conns, self.idle_s, self.max_bytes, self.connect_timeout = tuple(ports), max_conns, idle_s, max_bytes, connect_timeout
        self.stats = {"connections": 0, "blocked": 0, "bytes": 0, "over_limit": 0}
        self.blocked: list[str] = []          # host names only, never a path or content
        self.port = 0
        self._lock = threading.Lock()
        self._socks: set[socket.socket] = set()
        self._active = 0
        self._stop = threading.Event()
        self._srv: socket.socket | None = None

    # ---- lifecycle ----
    def start(self) -> "EgressProxy":
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(64)
        self.port = self._srv.getsockname()[1]
        self._srv.settimeout(0.5)
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            if self._srv:
                self._srv.close()
        except OSError:
            pass
        with self._lock:
            socks = list(self._socks)
        for s in socks:
            try:
                s.close()
            except OSError:
                pass

    def __enter__(self):
        return self.start()

    def __exit__(self, *a):
        self.stop()

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                c, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self._lock:
                over = self._active >= self.max_conns
                if not over:
                    self._active += 1
                    self._socks.add(c)
            if over:
                try:
                    c.sendall(b"HTTP/1.1 503 Busy\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                finally:
                    c.close()
                continue
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    # ---- the rule ----
    def pick(self, host: str, port: int) -> str:
        """Resolve once, check every address, return the ONE address to connect to. Raises Refused."""
        if port not in self.ports:
            raise Refused(f"port {port} is not a web port")
        host = (host or "").rstrip(".").lower()
        if not host or web.name_blocked(host):
            raise Refused(f"{host or 'no name'} is a local name")
        lit = _literal(host)
        if lit is not None:
            ips = [lit]
        else:
            try:
                infos = self.resolver(host, port, type=socket.SOCK_STREAM)
            except (socket.gaierror, UnicodeError, OSError):
                raise Refused(f"cannot find {host}") from None
            ips = []
            for i in infos:
                try:
                    ips.append(ipaddress.ip_address(str(i[4][0]).split("%")[0]))
                except ValueError:
                    continue
        if not ips:
            raise Refused(f"no address for {host}")
        for ip in ips:
            if not self.allow_ip(ip):
                raise Refused(f"{host} resolves to a non-public address")       # ANY private answer refuses the whole name (a rebinding mix is not trusted)
        ips.sort(key=lambda a: a.version)          # prefer IPv4
        return str(ips[0])

    # ---- one connection ----
    def _serve(self, c: socket.socket) -> None:
        up = None
        try:
            c.settimeout(self.idle_s)
            head, rest = self._read_head(c)
            lines = head.split(b"\r\n")
            parts = lines[0].decode("latin-1").split(" ", 2)
            if len(parts) != 3:
                raise ValueError("bad request line")
            method, target = parts[0].upper(), parts[1]
            self.stats["connections"] += 1
            if method == "CONNECT":
                host, _, port = target.rpartition(":")
                ip = self.pick(host.strip("[]"), int(port))
                up = socket.create_connection((ip, int(port)), timeout=self.connect_timeout)
                c.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self._relay(c, up, rest)
                return
            u = urlsplit(target)
            if u.scheme != "http" or not u.hostname:
                raise Refused("only web addresses")
            port = u.port or 80
            ip = self.pick(u.hostname, port)
            up = socket.create_connection((ip, port), timeout=self.connect_timeout)
            path = (u.path or "/") + (("?" + u.query) if u.query else "")
            out = [f"{method} {path} HTTP/1.1".encode("latin-1")]
            for h in lines[1:]:
                name = h.split(b":", 1)[0].strip().lower()
                if name and name not in HOP:
                    out.append(h)
            out.append(b"Connection: close")
            up.sendall(b"\r\n".join(out) + b"\r\n\r\n" + rest)
            self._relay(c, up, b"")
        except Refused as e:
            self._refuse(c, str(e))
        except (OSError, ValueError, UnicodeError):
            try:
                c.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
        finally:
            for s in (c, up):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass
            with self._lock:
                self._active -= 1
                self._socks.discard(c)
                if up is not None:
                    self._socks.discard(up)

    def _refuse(self, c: socket.socket, why: str) -> None:
        self.stats["blocked"] += 1
        self.blocked.append(why.split(" ")[0][:80])
        log.info("egress proxy refused: %s", why)
        body = b"Blocked: not the public internet."
        try:
            c.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        except OSError:
            pass

    @staticmethod
    def _read_head(c: socket.socket) -> tuple[bytes, bytes]:
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = c.recv(4096)
            if not chunk:
                raise ValueError("closed")
            buf += chunk
            if len(buf) > MAX_HEAD:
                raise ValueError("header too large")
        head, _, rest = buf.partition(b"\r\n\r\n")
        return head, rest

    def _relay(self, a: socket.socket, b: socket.socket, preload: bytes) -> None:
        if preload:
            b.sendall(preload)
        sel = selectors.DefaultSelector()
        a.setblocking(False); b.setblocking(False)
        sel.register(a, selectors.EVENT_READ, b)
        sel.register(b, selectors.EVENT_READ, a)
        last = time.monotonic()
        try:
            while not self._stop.is_set():
                events = sel.select(timeout=1.0)
                if not events:
                    if time.monotonic() - last > self.idle_s:
                        return
                    continue
                for key, _ in events:
                    src, dst = key.fileobj, key.data
                    try:
                        data = src.recv(65536)
                    except (BlockingIOError, InterruptedError):
                        continue
                    if not data:
                        return
                    last = time.monotonic()
                    with self._lock:
                        self.stats["bytes"] += len(data)
                        over = self.stats["bytes"] > self.max_bytes
                    if over:
                        self.stats["over_limit"] += 1
                        return                                  # a page that streams forever is cut off
                    dst.setblocking(True)
                    dst.settimeout(self.idle_s)
                    dst.sendall(data)
                    dst.setblocking(False)
        finally:
            sel.close()
