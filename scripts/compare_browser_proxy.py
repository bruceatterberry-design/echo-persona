"""Before/after check for the browser egress proxy (core/egress_proxy.py): the same real pages read with the proxy OFF and ON. Needs the internet and Chrome.
    .venv/bin/python scripts/compare_browser_proxy.py"""
import os, re, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from core import jsbrowser, web

URLS = ["https://example.com", "http://quotes.toscrape.com/js/", "https://quotes.toscrape.com/js/", "https://news.ycombinator.com",
        "https://en.wikipedia.org/wiki/Main_Page", "https://www.nasa.gov", "https://react.dev", "https://httpbin.org/html"]

def words(t): return set(re.findall(r"[a-z0-9']{3,}", t.lower()))

def read(url, on):
    os.environ["ECHO_BROWSER_PROXY"] = "1" if on else "0"
    t = time.perf_counter()
    try:
        html, final = jsbrowser.render(url)
        text = web.readable(html, final).text
        return {"ok": True, "s": round(time.perf_counter() - t, 1), "chars": len(text), "words": words(text), "final": final}
    except Exception as e:
        return {"ok": False, "s": round(time.perf_counter() - t, 1), "err": f"{type(e).__name__}: {str(e)[:70]}", "words": set(), "chars": 0}

print(f"{'page':44} {'off: s/chars':>16} {'on: s/chars':>16} {'same words':>11}")
bad = 0
for u in URLS:
    a, b = read(u, False), read(u, True)
    sim = len(a["words"] & b["words"]) / max(1, len(a["words"] | b["words"]))
    flag = "" if (a["ok"] == b["ok"] and (not a["ok"] or sim >= 0.8)) else "  <-- DIFFERENT"
    bad += bool(flag)
    print(f"{u[:44]:44} {str(a['s'])+'s/'+str(a['chars']):>16} {str(b['s'])+'s/'+str(b['chars']):>16} {sim:>10.0%}{flag}" + (f"  off:{a.get('err')} on:{b.get('err')}" if not (a['ok'] and b['ok']) else ""))
print("pages that read differently:", bad)
