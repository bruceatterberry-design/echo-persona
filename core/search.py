"""Web search for Echo (JARVIS integration step 5; JARVIS used the `ddgs` package, this needs none).

DuckDuckGo's plain HTML results page, fetched through core/web.py (public internet only, size limits). Ads are skipped,
DuckDuckGo's redirect links are unwrapped to the real address, and only http(s) results are kept. The search words go to
DuckDuckGo (no account, no cookies); nothing else does. Results are untrusted data like any web page.
"""
from __future__ import annotations

import base64
import html as html_mod
import html.parser
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlencode, urlsplit

from core import web

ENDPOINT = "https://html.duckduckgo.com/html/?q="


@dataclass
class Hit:
    title: str
    url: str
    snippet: str


class _Results(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hits: list[Hit] = []
        self._ad = False          # inside an ad block
        self._field = None        # "title" | "snippet"
        self._href = ""
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class") or ""
        if tag == "div" and "result" in cls.split():
            self._ad = "result--ad" in cls
        if self._ad:
            return
        if tag == "a" and "result__a" in cls.split():
            self._field, self._href, self._buf = "title", a.get("href") or "", []
        elif tag in ("a", "div", "td") and "result__snippet" in cls.split():
            self._field, self._buf = "snippet", []

    def handle_endtag(self, tag):
        if self._field == "title" and tag == "a":
            url = unwrap(self._href)
            if url:
                self.hits.append(Hit(_clean("".join(self._buf)), url, ""))
            self._field = None
        elif self._field == "snippet" and tag in ("a", "div", "td"):
            if self.hits and not self.hits[-1].snippet:
                self.hits[-1].snippet = _clean("".join(self._buf))
            self._field = None

    def handle_data(self, data):
        if self._field:
            self._buf.append(data)


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def unwrap(href: str) -> str | None:
    """DuckDuckGo's //duckduckgo.com/l/?uddg=<real address> → the real address (http/https only)."""
    if href.startswith("//"):
        href = "https:" + href
    p = urlsplit(href)
    if (p.hostname or "").endswith("duckduckgo.com") and p.path.startswith("/l/"):
        href = (parse_qs(p.query).get("uddg") or [""])[0]
        p = urlsplit(href)
    if p.scheme not in ("http", "https") or not p.hostname or (p.hostname or "").endswith("duckduckgo.com"):
        return None
    return href


def parse(html_src: str, limit: int = 6) -> list[Hit]:
    r = _Results()
    r.feed(html_src)
    seen, out = set(), []
    for h in r.hits:
        if h.url not in seen:
            seen.add(h.url)
            out.append(h)
    return out[:limit]


CONFIG = Path(__file__).resolve().parent.parent / "config" / "search.json"
last_provider = ""   # which engine answered last (for logs and the "where this came from" note)


def _settings() -> dict:
    cfg = {"providers": ["google", "duckduckgo", "bing"], "google_key": "", "google_cx": ""}
    try:
        cfg.update(json.loads(CONFIG.read_text()))
    except (OSError, ValueError):
        pass
    return cfg


def unwrap_bing(href: str) -> str | None:
    """Bing's /ck/a?...&u=a1<base64 of the real address> -> the real address (http/https only)."""
    href = html_mod.unescape(href)
    p = urlsplit(href)
    if (p.hostname or "").endswith("bing.com"):
        u = (parse_qs(p.query).get("u") or [""])[0]
        if not u.startswith("a1"):
            return None
        try:
            href = base64.urlsafe_b64decode(u[2:] + "=" * (-len(u[2:]) % 4)).decode()
        except (ValueError, UnicodeError):
            return None
        p = urlsplit(href)
    return href if p.scheme in ("http", "https") and p.hostname and not (p.hostname or "").endswith("bing.com") else None


def parse_bing(html_src: str, limit: int = 6) -> list[Hit]:
    out, seen = [], set()
    for m in re.finditer(r'<li class="b_algo".*?</li>', html_src, re.S):
        blk = m.group(0)
        a = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
        if not a:
            continue
        url = unwrap_bing(a.group(1))
        if not url or url in seen:
            continue
        seen.add(url)
        para = re.search(r'<p[^>]*>(.*?)</p>', blk, re.S)
        strip = lambda x: _clean(html_mod.unescape(re.sub(r"<[^>]+>", " ", x)))
        out.append(Hit(strip(a.group(2)), url, strip(para.group(1)) if para else ""))
    return out[:limit]


def _google(query: str, limit: int, cfg: dict) -> list[Hit]:
    """Google's own Programmable Search (Custom Search JSON API): needs an API key and a search-engine id in config/search.json."""
    if not (cfg.get("google_key") and cfg.get("google_cx")):
        return []
    f = web.fetch("https://www.googleapis.com/customsearch/v1?" + urlencode({"key": cfg["google_key"], "cx": cfg["google_cx"],
                  "q": query, "num": min(limit, 10)}), max_bytes=1024 * 1024, allowed={"application/json"})
    return [Hit(_clean(i.get("title", "")), i["link"], _clean(i.get("snippet", "")))
            for i in json.loads(f.text).get("items", []) if str(i.get("link", "")).startswith(("http://", "https://"))][:limit]


def _ddg(query: str, limit: int) -> list[Hit]:
    f = web.fetch(ENDPOINT + quote_plus(query), max_bytes=2 * 1024 * 1024, allowed=web.TEXT_TYPES)
    return parse(f.text, limit)


def _bing(query: str, limit: int) -> list[Hit]:
    f = web.fetch("https://www.bing.com/search?setlang=en&cc=us&q=" + quote_plus(query), max_bytes=2 * 1024 * 1024, allowed=web.TEXT_TYPES)
    return parse_bing(f.text, limit)


def search(query: str, limit: int = 6) -> list[Hit]:
    """Try each engine in turn (config/search.json "providers"); the first one with results wins. A blip on one engine
    (the 2026-11-15 failure: DuckDuckGo timed out and the loved one got nothing) no longer ends the search."""
    global last_provider
    query = _clean(query)[:300]
    if not query:
        return []
    cfg = _settings()
    errors = []
    for name in cfg["providers"]:
        for attempt in range(2 if name == "duckduckgo" else 1):
            try:
                hits = (_google(query, limit, cfg) if name == "google" else _ddg(query, limit) if name == "duckduckgo"
                        else _bing(query, limit) if name == "bing" else [])
            except (web.FetchError, web.UnsafeAddress, ValueError, KeyError) as e:
                errors.append(f"{name}: {type(e).__name__}")
                continue
            if hits:
                last_provider = name
                return hits
            break
    if errors and len(errors) >= len(cfg["providers"]):
        raise web.FetchError("none of the search engines answered (" + ", ".join(errors) + ")")
    return []
