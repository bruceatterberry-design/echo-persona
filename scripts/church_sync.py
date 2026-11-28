"""Read Riverside First UMC's public website and write data/church/latest.json (the owner, 2026-11-18). Run by LaunchAgent com.echopersona.church a few times a day.

    uv run --frozen python scripts/church_sync.py            # one polite pass (about 5 requests), then exit
    uv run --frozen python scripts/church_sync.py --show     # print what the snapshot holds (no prayer names), nothing fetched

What it reads and how it is parsed: core/church.py. It only does plain GETs of public pages, at most 6 a run with a pause between, a polite User-Agent, and a download size cap.
If a part fails, the last good version of that part is kept and the error is recorded; one bad page never wipes the rest. Everything stays on this Mac (data/church, owner-only).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import church  # noqa: E402

OUT = ROOT / "data" / "church"
UA = "echo-church-companion/1.0 (a private personal assistant for a church member; reads public pages a few times a day)"
FEED = "https://us16.campaign-archive.com/feed?u=b9878b59a0078e86ee36340ca&id=5b2b4d54be"
MAX_BYTES = {"html": 3_000_000, "feed": 4_000_000, "pdf": 15_000_000, "img": 6_000_000}
ALLOWED = ("www.examplefirstumc.org", "examplefirstumc.squarespace.com", "us16.campaign-archive.com", "mailchi.mp", "mcusercontent.com")


def http(url: str, kind: str = "html") -> bytes:
    host = re.match(r"https://([^/]+)/", url + "/")
    if not host or not any(host.group(1) == a or host.group(1).endswith("." + a) for a in ALLOWED):
        raise ValueError("address not allowed")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(MAX_BYTES[kind] + 1)
    if len(data) > MAX_BYTES[kind]:
        raise ValueError("too large")
    time.sleep(1.0)                                                      # polite pause
    return data


def pdftext(pdf: Path) -> str:
    """The PDF's text through macOS PDFKit (the helper is compiled once from scripts/pdftext.swift)."""
    exe, src = OUT / "pdftext", ROOT / "scripts" / "pdftext.swift"
    if not exe.exists() or exe.stat().st_mtime < src.stat().st_mtime:
        subprocess.run(["swiftc", "-O", str(src), "-o", str(exe)], check=True, capture_output=True, timeout=240)
    r = subprocess.run([str(exe), str(pdf)], capture_output=True, text=True, timeout=90)
    if r.returncode != 0:
        raise ValueError("could not read the PDF")
    return r.stdout


def read_picture(img: bytes) -> list[str]:
    """The text in a picture, through macOS's on-device text recognition (scripts/ocr.swift, compiled once). Nothing leaves this Mac."""
    exe, src = OUT / "ocr" / "ocr", ROOT / "scripts" / "ocr.swift"
    exe.parent.mkdir(parents=True, exist_ok=True)
    if not exe.exists() or exe.stat().st_mtime < src.stat().st_mtime:
        subprocess.run(["swiftc", "-O", str(src), "-o", str(exe)], check=True, capture_output=True, timeout=240)
    fd, tmp = tempfile.mkstemp(dir=OUT, suffix=".img")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(img)
        r = subprocess.run([str(exe), tmp], capture_output=True, text=True, timeout=60)
    finally:
        Path(tmp).unlink(missing_ok=True)
    if r.returncode != 0:
        raise ValueError("could not read the picture")
    return [x for x in r.stdout.splitlines() if x.strip()]


def run(fetch=http, read_pdf=pdftext, now: float | None = None, read_img=read_picture) -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    OUT.chmod(0o700)
    now = now or time.time()
    try:
        data = json.loads((OUT / "latest.json").read_text())
    except (OSError, ValueError):
        data = {}
    errors: list[str] = []

    def part(name: str, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {type(e).__name__}")
            return None

    worship = part("worship page", lambda: church.parse_worship(fetch(church.SITE + "/worship").decode("utf-8", "replace")))
    if worship:
        data["worship"] = worship
    latest = part("eNews list", lambda: church.parse_feed(fetch(FEED, "feed").decode("utf-8", "replace")))
    if latest and latest.get("url"):
        page = part("eNews page", lambda: fetch(latest["url"]).decode("utf-8", "replace"))
        en = part("eNews", lambda: church.parse_enews(page)) if page else None
        if en:
            cache = data.get("ocr_cache") or {}
            flyers = []
            for u in church.enews_images(page):                              # the event flyers are pictures: read each once and remember it (by address)
                key = hashlib.sha256(u.encode()).hexdigest()[:16]
                if key not in cache:
                    got = part("eNews picture", lambda u=u: read_img(fetch(u, "img")))
                    if got is None:
                        continue
                    cache[key] = got
                f = church.flyer_from_lines(cache[key])
                if f:
                    flyers.append(f)
            data["ocr_cache"] = dict(list(cache.items())[-40:])
            data["enews"] = {**en, "title": latest["title"], "url": latest["url"], "date": latest["date"], "flyers": flyers[:10]}
    bulletin_url = (data.get("worship") or {}).get("bulletin_url") or (data.get("enews") or {}).get("bulletin_url")
    if bulletin_url:
        def read_bulletin():
            pdf = fetch(bulletin_url, "pdf")
            sha = hashlib.sha256(pdf).hexdigest()
            if sha == data.get("bulletin_sha") and data.get("week"):
                return None                                           # same bulletin as last time: nothing to re-read
            fd, tmp = tempfile.mkstemp(dir=OUT, suffix=".pdf")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(pdf)
                text = church.fix_ligatures(read_pdf(Path(tmp)))
            finally:
                Path(tmp).unlink(missing_ok=True)
            b = church.parse_bulletin(text)
            if not b["week"] and not b["prayers"]:
                raise ValueError("nothing readable in the bulletin")
            return b, sha
        got = part("Sunday bulletin", read_bulletin)
        if got:
            (b, sha) = got
            data.update({"week": b["week"], "prayers": b["prayers"], "bulletin_sha": sha, "bulletin_url": bulletin_url})
    home = part("home page", lambda: fetch(church.SITE + "/").decode("utf-8", "replace"))
    if home:
        m = re.search(r'href="(/s/([A-Za-z]+)-(\d{4})-Newsletter\.pdf)"', home)
        if m:
            data["newsletter"] = {"month": f"{m.group(2)} {m.group(3)}", "url": church.SITE + m.group(1)}
    data["watch"] = {"youtube": church.YOUTUBE, "streams": church.YOUTUBE + "/streams", "vimeo_archive": "https://vimeo.com/examplefumc"}
    data["errors"] = errors
    data["read_ts"] = now
    data["read_at"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    fd, tmp = tempfile.mkstemp(dir=OUT, prefix=".l-")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, OUT / "latest.json")
    return data


if __name__ == "__main__":
    if "--show" in sys.argv:
        d = church.snapshot(ROOT)
        d.pop("prayers", None)
        print(json.dumps(d, indent=1)[:3000])
    else:
        d = run()
        print(time.strftime("%H:%M:%S"), "church read:", "week" if d.get("week") else "no week", "|", "prayers" if d.get("prayers") else "no prayers", "|", "eNews" if d.get("enews") else "no eNews",
              "| errors:", d["errors"] or "none", flush=True)
