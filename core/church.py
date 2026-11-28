"""Riverside First UMC: this week's activities, the prayer list, events and special programs, read from the church's own PUBLIC website (the owner, 2026-11-18).

Sources (all public pages of https://www.examplefirstumc.org, read politely a few times a day by scripts/church_sync.py, never more than a handful of requests):
  * the worship page  -> worship times, the sermon series, and the link to this week's Sunday bulletin (a PDF)
  * the Sunday bulletin PDF -> the week's calendar (day by day) and the prayer list (In Sympathy / New Requests / Ongoing Prayers). The PDF's text is read with macOS's own PDF reader
    (scripts/pdftext.swift) because a plain parser cannot read its fonts.
  * the latest eNews (the church's Mailchimp archive feed) -> the week's theme and scripture, and the headings of the events and special programs (their details are pictures, so they are
    shown as headings with a link, never guessed)
  * the monthly newsletter PDF -> only its link and month (it is mostly pictures)
Result: data/church/latest.json, which the Church plugin's screens (and Echo, when asked) read through the core. Nothing is invented: every piece says where and when it was read, and a part
that could not be read is left out and said so. The prayer list names real people: it stays on this Mac, is shown only in the plugin and spoken only when asked, and is never saved into Echo's
memory, never sent to Claude or any outside service. This module is pure parsing + reading the snapshot (standard library only).
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = "https://www.examplefirstumc.org"
YOUTUBE = "https://www.youtube.com/@examplechurch"
DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
TIME = re.compile(r"^(\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?)\s*(?:[-–—]\s*(.*))?$", re.I)
RANGE = re.compile(rf"^({MONTHS})\s+(\d{{1,2}})\s*[-–]\s*(?:({MONTHS})\s+)?(\d{{1,2}})$")
GENERAL = re.compile(r"\b(food bank|our pastors|church$|those in recovery|our community|troops|first responders|our country)\b", re.I)
SCRIPTURE = re.compile(r"^(?:[1-3]\s)?[A-Z][a-z]+(?:\s[A-Z][a-z]+)?\s\d{1,3}:\d{1,3}(?:[-–]\d{1,3})?$")


# ---------- the PDF's missing letters ----------
def _wordlists() -> tuple[set[str], set[str]]:
    """(English words, first names) from macOS's own dictionary files; empty sets if they are missing."""
    def load(f: str) -> set[str]:
        try:
            return {w.strip().lower() for w in Path(f).read_text(errors="ignore").splitlines()}
        except OSError:
            return set()
    return load("/usr/share/dict/words"), load("/usr/share/dict/propernames")


_LISTS: tuple[set[str], set[str]] | None = None


def fix_ligatures(text: str, lists: tuple[set[str], set[str]] | None = None) -> str:
    """The bulletin's font stores the letter pairs "tt" and "ti" as one glyph that comes out as U+FFFD ("Pe\ufffdy", "addi\ufffdons"). Put the right pair back. A lower-case word: whichever choice is an
    English word, else "ti". A capitalised word (a name): "tt" (Petty, Betts, Puckett) unless the "ti" version is a known first name (Christine). Best effort; never touches text without the mark."""
    global _LISTS
    if "\ufffd" not in text:
        return text
    if lists is None:
        _LISTS = _LISTS if _LISTS is not None else _wordlists()
        lists = _LISTS
    words, names = lists

    def combos(tok: str):
        marks = tok.count("\ufffd")
        for n in range(2 ** min(marks, 4)):
            it = iter(range(marks))
            yield re.sub("\ufffd", lambda _: "ti" if (n >> next(it)) & 1 else "tt", tok)

    def one(m: re.Match) -> str:
        tok = m.group(0)
        if tok.count("\ufffd") > 4:
            return tok.replace("\ufffd", "tt")
        key = lambda t: re.sub(r"[^A-Za-z]", "", t).lower()          # noqa: E731
        if tok[:1].isupper():
            cs = list(combos(tok))
            return next((t for t in cs if key(t) in words and key(t) not in names), None) or next((t for t in cs if key(t) in names), None) or cs[0]
        return next((t for t in combos(tok) if key(t) in words), None) or tok.replace("\ufffd", "ti")
    return re.sub(r"[A-Za-z’'\-\ufffd]*\ufffd[A-Za-z’'\-\ufffd]*", one, text)


# ---------- bulletin ----------
def _split_names(s: str) -> list[str]:
    s = re.sub(r"(\w)-\n(\w)", r"\1\2", s)                                           # "Bea-\ndles" -> "Beadles"
    s = re.sub(r"\s+", " ", s).strip()
    return [re.sub(r"^&\s*", "", p).strip(" .") for p in re.split(r",\s*", s) if re.sub(r"^&\s*", "", p).strip(" .")]


def parse_bulletin(text: str) -> dict:
    """{"week": {"label", "days": [{"day", "items": [{"time", "what"}]}]} | None, "prayers": {"sympathy", "new", "ongoing", "general", "send_changes_to"} | None}"""
    lines = [l.strip() for l in text.replace("\r", "\n").split("\n")]
    out: dict = {"week": None, "prayers": None}
    # the calendar
    start = next((i for i, l in enumerate(lines) if RANGE.match(l)), None)
    if start is not None:
        days: list[dict] = []
        for l in lines[start + 1:]:
            if l in DAYS:
                days.append({"day": l, "items": []})
            elif days and (m := TIME.match(l)):
                days[-1]["items"].append({"time": re.sub(r"\.", "", m.group(1)).replace(" ", "").lower(), "what": (m.group(2) or "").strip()})
            elif "churchcenter" in l.lower() or (l and any(d["items"] for d in days)):           # the calendar is over (the web address, or any other kind of line)
                break
        if any(d["items"] for d in days):
            out["week"] = {"label": lines[start], "days": [d for d in days if d["items"]]}
    # the prayer list
    heads = {"In Sympathy": "sympathy", "New Requests": "new", "Ongoing Prayers": "ongoing"}
    idx = {k: i for i, l in enumerate(lines) for k, v in heads.items() if l.lower() == k.lower()}
    if idx:
        end = next((i for i, l in enumerate(lines) if l.lower().startswith("please send removals")), len(lines))
        order = sorted(idx.items(), key=lambda kv: kv[1])
        got: dict[str, list[str]] = {"sympathy": [], "new": [], "ongoing": [], "general": []}
        for n, (name, i) in enumerate(order):
            stop = order[n + 1][1] if n + 1 < len(order) else end
            block = [l for l in lines[i + 1:stop] if l]
            key = heads[name]
            g0 = next((k for k, l in enumerate(block) if GENERAL.search(l)), None)       # the general intentions start on their own line ("Ken-Tenn Food Bank, Our Pastors ...")
            if g0 is not None and key != "sympathy":
                got["general"] += [re.sub(r"^&\s*", "", x).strip() for x in re.split(r",\s*", re.sub(r"\s+", " ", " ".join(block[g0:]))) if x.strip(" &.")]
                block = block[:g0]
            body = "\n".join(block)
            if key == "sympathy":
                got["sympathy"] = [re.sub(r"\s+", " ", l).strip() for l in body.split("\n") if l.strip()]
            else:
                got[key] += _split_names(body)
        mail = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", "\n".join(lines[end:end + 4]))
        out["prayers"] = {**got, "send_changes_to": mail.group(0) if mail else ""}
    return out


# ---------- eNews, worship page ----------
def _text_lines(html_text: str) -> list[str]:
    import html as _h
    h = re.sub(r"(?is)<(script|style|noscript|head).*?</\1>", " ", html_text)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h\d>|</li>|</td>", "\n", h)
    t = _h.unescape(re.sub(r"<[^>]+>", " ", h))
    return [re.sub(r"[ \t\xa0]+", " ", l).strip() for l in t.split("\n") if l.strip()]


def parse_enews(html_text: str) -> dict:
    """{"topic": [lines before the bulletin link: series, subject, scripture], "scripture", "items": [headings], "bulletin_url", "notes": []} from one eNews issue page."""
    lines = _text_lines(html_text)
    try:
        a = next(i for i, l in enumerate(lines) if re.match(r"^(E-?News)$", l, re.I)) + 1
    except StopIteration:
        return {"topic": [], "scripture": "", "items": [], "bulletin_url": "", "notes": []}
    a += 1 if a < len(lines) and re.match(rf"^({MONTHS})\s+\d", lines[a]) else 0
    end = next((i for i, l in enumerate(lines) if l.lower().startswith("copyright")), len(lines))
    body = [l for l in lines[a:end] if l not in ("-->", "<!--") and not l.lower().startswith(("want to change", "you can update"))]
    cut = next((i for i, l in enumerate(body) if l.lower() == "sunday bulletin"), None)
    topic = body[:cut] if cut is not None else []
    rest = body[cut + 1:] if cut is not None else body
    notes = [l for l in rest if len(l) > 40 or l.lower().startswith("click here")]
    items = [l for l in rest if l not in notes and 2 < len(l) <= 60]
    link = re.search(r'href="(https?://[^"]*[Bb]ulletin[^"]*\.pdf)"', html_text)
    return {"topic": topic[:4], "scripture": next((l for l in topic if SCRIPTURE.match(l)), ""), "items": items[:14], "bulletin_url": link.group(1) if link else "",
            "notes": [n for n in notes if not n.lower().startswith("click here")][:3]}


DATEISH = re.compile(rf"\b(?:{MONTHS}|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\b\.?|\b(?:Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday)s?\b|\b\d{{1,2}}(?::\d{{2}})?\s*[ap]\.?m\b|\b\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?\b", re.I)


DATEPART = re.compile(rf"\b(?:{MONTHS}|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\b|\b\d{{1,2}}:\d{{2}}\b|\b\d{{1,2}}\s*[ap]\.?m\b|\b\d{{1,2}}/\d{{1,2}}\b", re.I)


def enews_images(html_text: str) -> list[str]:
    """The big pictures of an eNews issue (its event flyers), in order. Icons and tiny images are skipped; only the newsletter service's own picture host is allowed."""
    out = []
    for tag in re.findall(r"<img\b[^>]*>", html_text):
        src, w = re.search(r'src="([^"]+)"', tag), re.search(r'width="?(\d+)', tag)
        if src and w and int(w.group(1)) >= 500 and "/icons/" not in src.group(1):
            u = src.group(1).replace("&amp;", "&")
            if re.match(r"https://(?:[a-z0-9-]+\.)*mcusercontent\.com/", u) and u not in out:
                out.append(u)
    return out[:14]


def flyer_from_lines(lines: list[str]) -> dict | None:
    """One flyer's text, as read from the picture by the Mac's text reader: {"title", "details": [...]}. Only a picture that names a date, a day or a time is an event or notice; art and slogans are dropped.
    The reading can have small mistakes ("Tanksgiving Neal"), so the plugin says it was read from a picture."""
    ls = [re.sub(r"\s+", " ", x).strip() for x in lines]
    ls = [x for x in ls if len(re.sub(r"[^A-Za-z0-9]", "", x)) >= 3]
    if len(ls) < 2 or not DATEISH.search(" ".join(ls)):
        return None
    title = ls[0]
    if len(ls) > 2 and len(ls[0]) <= 40 and len(ls[1]) <= 30 and not DATEPART.search(ls[0]) and not DATEPART.search(ls[1]):
        title, ls = f"{ls[0]} {ls[1]}", ls[1:]                      # a two-line heading ("Donuts / AND DISCIPLES", "5TH SUNDAY / BRUNCH"); a month or a time starts the details instead
    return {"title": title[:70], "details": [x[:110] for x in ls[1:9]]}


def parse_worship(html_text: str) -> dict:
    t = " ".join(_text_lines(html_text))
    series = re.search(r"[\"“”]([^\"“”]{2,40})[\"“”]\s*Sermon Series", t)
    link = re.search(r'href="(/s/[^"]*[Bb]ulletin[^"]*\.pdf)"', html_text)
    times = [{"name": n, "time": re.sub(r"\.", "", m.group(1)).replace(" ", "").lower()} for n in ("First Light", "New Day")
             if (m := re.search(re.escape(n) + r"\s*(?:@|-|–|at)?\s*(\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?)", t, re.I))]
    return {"series": series.group(1).strip() if series else "", "bulletin_url": (SITE + link.group(1)) if link else "", "times": times}


def parse_feed(xml: str) -> dict | None:
    """The newest issue of the church's eNews archive feed: {"title", "url", "date"}."""
    m = re.search(r"<item>(.*?)</item>", xml, re.S)
    if not m:
        return None
    it = m.group(1)
    title = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", it, re.S)
    link = re.search(r"<link>(.*?)</link>", it)
    date = re.search(r"<pubDate>(.*?)</pubDate>", it)
    return {"title": (title.group(1).strip() if title else ""), "url": (link.group(1).strip() if link else ""), "date": (date.group(1).strip() if date else "")}


# ---------- the snapshot ----------
def snapshot(root: Path = ROOT, now: float | None = None) -> dict:
    """What the plugin's screens read: data/church/latest.json plus how old it is. Never raises; {"ok": False, ...} when nothing has been read yet."""
    try:
        d = json.loads((root / "data" / "church" / "latest.json").read_text())
        if not isinstance(d, dict):
            raise ValueError
    except (OSError, ValueError):
        return {"ok": False, "why": "The church website hasn't been read yet.", "watch": {"youtube": YOUTUBE, "streams": YOUTUBE + "/streams"}}
    now = now or time.time()
    d["age_hours"] = round((now - float(d.get("read_ts", 0))) / 3600, 1) if d.get("read_ts") else None
    d["ok"] = True
    return d


def as_text(d: dict, parts: tuple[str, ...] = ("week", "events")) -> str:
    """A plain-text version for Echo. Prayer names only when asked for ("prayers" in parts)."""
    if not d.get("ok"):
        return "CHURCH WEBSITE: " + d.get("why", "not read yet")
    out = [f"FROM THE CHURCH WEBSITE (read {d.get('read_at', '?')}; the church's own pages, shown as published):"]
    wk = d.get("week")
    if "week" in parts and wk:
        out.append(f"This week ({wk['label']}):")
        out += [f"  {x['day']}: " + "; ".join(f"{i['time']} {i['what']}".strip() for i in x["items"]) for x in wk["days"]]
    en = d.get("enews") or {}
    if "events" in parts and en:
        if en.get("topic"):
            out.append("This week's worship theme: " + " - ".join(en["topic"]) + ".")
        for f in en.get("flyers") or []:
            out.append(f"  EVENT/NOTICE (read from the eNews picture): {f['title']}: " + " / ".join(f["details"]))
        if en.get("items") and not en.get("flyers"):
            out.append(f"In the latest eNews ({en.get('title', '')}): " + "; ".join(en["items"]) + ". (The dates and details are in the eNews pictures: " + en.get("url", "") + ")")
    if "prayers" in parts and d.get("prayers"):
        p = d["prayers"]
        out.append("PRAYER LIST (from the Sunday bulletin; private, never shared):")
        for key, label in (("sympathy", "In sympathy"), ("new", "New requests"), ("ongoing", "Ongoing prayers"), ("general", "Also praying for")):
            if p.get(key):
                out.append(f"  {label}: " + "; ".join(p[key]))
    if d.get("errors"):
        out.append("Could not read: " + "; ".join(d["errors"]))
    return "\n".join(out)
