"""Echo's friendly greeting when his camera sees the loved one or the owner (the owner, 2026-11-19): "Good morning the loved one! I hope you have a great day!", sometimes with a flower picture.

When: the camera recognised the owner or the loved one (confirmed by their own labelled faces, not a guess below the bar), now and again (not every time), never in the night's quiet hours.
What: Echo's own local model writes it for the time of day and decides himself whether flowers would make it nicer; it is told the greetings it already sent so it varies.
Where: a text from this Mac (Messages via the owner's iPhone, same door as the alert texts) to THAT person's own phone. the owner's number is the one in config/alerts.json.
       the loved one's greeting is built but OFF until config/greetings.json says "loved_one_ok": true AND has her number (her earlier "no texts" rule needs HER yes, the owner's call to relay).
Everything is logged in data/greetings/log.jsonl. Standard library only (plus the local model over http); the sweep service calls run_once() every loop.
"""
from __future__ import annotations

import json
import os
import random
import re
import sqlite3
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL = "qwen3.5:9b-q4_K_M"
OLLAMA = "http://127.0.0.1:11434/api/chat"
PEOPLE = {"the owner": "owner", "the loved one": "loved_one"}
FLOWERS = ["tulip", "sunflower", "daisy", "rose", "lavender", "peony", "cherry blossom", "hydrangea", "marigold", "zinnia", "daffodil", "poppy", "dahlia", "wildflower meadow"]
DEFAULTS = {"enabled": True, "owner_to": "", "loved_one_to": "", "loved_one_ok": False, "chance": 0.5, "gap_hours": 6, "per_day": 2, "picture_chance": 0.5, "quiet": [22, 6], "min_sim": 0.55, "recent_minutes": 10}


def settings(root: Path = ROOT) -> dict:
    cfg = dict(DEFAULTS)
    try:
        d = json.loads((root / "config" / "greetings.json").read_text())
        if isinstance(d, dict):
            cfg.update({k: v for k, v in d.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    if not cfg["owner_to"]:                                     # the owner's own number is the one his alert texts already use
        try:
            cfg["owner_to"] = str(json.loads((root / "config" / "alerts.json").read_text()).get("text_owner_to") or "")
        except (OSError, ValueError):
            pass
    return cfg


def daypart(now: float) -> str:
    h = time.localtime(now).tm_hour
    return "morning" if 5 <= h < 11 else "midday" if 11 <= h < 14 else "afternoon" if 14 <= h < 17 else "evening" if 17 <= h < 22 else "night"


def quiet(now: float, cfg: dict) -> bool:
    a, b = cfg["quiet"]
    h = time.localtime(now).tm_hour
    return (h >= a or h < b) if a > b else (a <= h < b)


def _state(root: Path) -> dict:
    try:
        d = json.loads((root / "data" / "greetings" / "state.json").read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(root: Path, st: dict) -> None:
    p = root / "data" / "greetings"
    p.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p, prefix=".s-")
    with os.fdopen(fd, "w") as f:
        json.dump(st, f)
    os.replace(tmp, p / "state.json")


def _log(root: Path, rec: dict) -> None:
    p = root / "data" / "greetings"
    p.mkdir(parents=True, exist_ok=True)
    with (p / "log.jsonl").open("a") as f:
        f.write(json.dumps(rec) + "\n")
    (p / "log.jsonl").chmod(0o600)


# ---- each person's own switch (the loved one or the owner can turn their greetings off and back on: the tablet's System screen, or just asking Echo) ----
def _prefs(root: Path) -> dict:
    try:
        d = json.loads((root / "data" / "greetings" / "prefs.json").read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def is_on(root: Path, who: str) -> bool:
    """Greetings are on unless THAT person turned them off. who: "owner" | "loved_one"."""
    v = _prefs(root).get(who)
    return not (isinstance(v, dict) and v.get("on") is False)


def set_on(root: Path, who: str, on: bool, now: float | None = None) -> bool:
    if who not in ("owner", "loved_one"):
        return False
    d = _prefs(root)
    d[who] = {"on": bool(on), "at": now or time.time()}
    p = root / "data" / "greetings"
    p.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p, prefix=".p-")
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    os.replace(tmp, p / "prefs.json")
    _log(root, {"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now or time.time())), "who": who, "switch": "on" if on else "off"})
    return True


_G = r"greetings?"
_OFF = re.compile(rf"\b(?:stop|quit|end|no more|turn off|switch off|disable|pause|don'?t (?:send|text)(?: me)?(?: any| the)?|i don'?t want)\b[^.?!]{{0,40}}\b{_G}\b|\b{_G}\b[^.?!]{{0,25}}\b(?:off|stop|pause)\b", re.I)
_ON = re.compile(rf"\b(?:turn|switch|put|start|send|text|enable|resume|bring)\b[^.?!]{{0,40}}\b{_G}\b[^.?!]{{0,25}}\b(?:on|back|again)\b|\b(?:turn|switch|start|enable|resume)\b[^.?!]{{0,20}}\b{_G}\b|\b{_G}\b[^.?!]{{0,25}}\b(?:back on|again|on)\b", re.I)


def parse_command(text: str) -> str | None:
    """"stop the greetings" / "turn greetings back on" -> "off" / "on"; anything else None. Needs the word greeting(s)."""
    t = text or ""
    if not re.search(_G, t, re.I):
        return None
    if _OFF.search(t) and not re.search(r"\bback on\b|\bon again\b|\bagain\b", t, re.I):
        return "off"
    return "on" if _ON.search(t) else None


def apply_command(root: Path, speaker: str | None, text: str) -> str | None:
    """The reply for a greetings command from the loved one or the owner (it changes only the speaker's own switch), or None if the message isn't one."""
    cmd = parse_command(text)
    if cmd is None:
        return None
    if speaker not in ("owner", "loved_one"):
        return "I'm not sure who's asking, so I haven't changed anything. Tell me who you are and say it again."
    set_on(root, speaker, cmd == "on")
    if cmd == "off":
        return "Okay, I've turned my greetings off for you. Just say \"turn the greetings back on\" any time, or use the switch on the System page."
    return "Okay, my greetings are back on for you. I'll say hello now and then when I see you."


def candidates(root: Path, now: float, cfg: dict, names: tuple[str, ...] = ("the owner", "the loved one")) -> list[dict]:
    """Recent camera sightings of the owner or the loved one that are strong enough, newest first: {"who": "the owner", "at", "view", "sim", "n"}."""
    db = root / "data" / "faces" / "faces.sqlite"
    if not db.is_file():
        return []
    lo = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - cfg["recent_minutes"] * 60))
    try:
        c = sqlite3.connect(db, timeout=5)
        rows = c.execute(f"""SELECT p.name, MAX(s.at), s.view, MAX(s.sim), COUNT(*), MAX(s.status='named') FROM subjects s JOIN people p ON p.id=s.person
                            WHERE s.kind='person' AND s.status IN ('auto','named') AND p.name IN ({','.join('?' * len(names))}) AND s.at>=? GROUP BY p.name, s.track ORDER BY 2 DESC""", (*names, lo)).fetchall()
        c.close()
    except sqlite3.Error:
        return []
    out = []
    for name, at, view, sim, n, named in rows:
        if named or (sim or 0) >= 0.65 or ((sim or 0) >= cfg["min_sim"] and n >= 2):       # a single weak match is not enough
            out.append({"who": name, "at": at, "view": view, "sim": sim, "n": n})
    return out


def pick(cands: list[dict], st: dict, cfg: dict, now: float, rand=random.random) -> dict | None:
    """The one sighting worth a greeting right now, or None. Rate limits are per person: a gap, a daily cap, and a coin flip so it stays an occasional treat."""
    if not cfg["enabled"] or quiet(now, cfg):
        return None
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    for c in cands:
        key = PEOPLE[c["who"]]
        last = float((st.get("last") or {}).get(key, 0))
        done = int(((st.get("day") or {}).get(today) or {}).get(key, 0))
        if now - last < cfg["gap_hours"] * 3600 or done >= cfg["per_day"]:
            continue
        if (st.get("coin") or {}).get(key, 0) and now - float(st["coin"][key]) < 20 * 60:      # already decided "not now" for this person lately: don't flip again every minute
            continue
        if rand() >= cfg["chance"]:
            st.setdefault("coin", {})[key] = now
            continue
        return c
    return None


def _ask(prompt: str) -> str:
    body = {"model": MODEL, "stream": False, "think": False, "format": "json", "options": {"temperature": 0.9},
            "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(OLLAMA, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())["message"]["content"]


BREAKS_RULES = re.compile(r"\b(?:look(?:s|ing)? (?:good|great|nice|handsome|beautiful|lovely|well)|camera|watching|i (?:can )?see you|saw you|spotted|noticed you|you(?:'re| are) (?:outside|out there|walking|standing))\b", re.I)


def compose(who: str, part: str, when: str, recent: list[str], ask=_ask) -> dict:
    """{"text", "flowers"}: Echo's own words for this person and time of day. Falls back to a plain kind line if his model can't answer."""
    sender = "the owner (the owner, the man who made me)" if who == "the owner" else "the loved one, the owner's wife"
    prompt = (f"You are Echo, the owner's digital self (he/him): warm, plain-spoken, a good friend. My outside camera just noticed {sender} near the house at {when} ({part}). "
              f"Write ONE short text message (under 220 characters) greeting them for the {part}, the way a thoughtful friend would who just caught sight of them: "
              "warm, fits the time of day, a good wish for the day or evening. Do NOT describe what they are doing or what they look like, and do not mention a camera. "
              + ("Use the name the loved one once. " if who == "the loved one" else "You may call him the owner once, or no name. No pet names for him. ")
              + "At most one emoji. Also decide yourself whether a picture of flowers would make it nicer right now (about half the time). "
              + ("Earlier greetings I sent (say something different): " + " | ".join(recent[-5:]) + ". " if recent else "")
              + 'Reply as JSON only: {"text": "...", "flowers": true or false}.')
    for _ in range(2):                                          # one retry if his wording breaks a rule
        try:
            d = json.loads(ask(prompt))
            text = " ".join(str(d.get("text", "")).split())[:240]
            if len(text) >= 8 and not BREAKS_RULES.search(text):
                return {"text": text, "flowers": bool(d.get("flowers"))}
        except Exception:  # noqa: BLE001
            break
    name = "the loved one" if who == "the loved one" else "the owner"
    plain = {"morning": f"Good morning, {name}! I hope you have a great day.", "midday": f"Hi {name}! I hope your day is going well.",
             "afternoon": f"Good afternoon, {name}! I hope the day is treating you kindly.", "evening": f"Good evening, {name}! I hope you're having a lovely one."}
    return {"text": plain.get(part, f"Hi {name}! Thinking of you."), "flowers": False}


def flower_picture(root: Path, fetch=None, rand=random.choice) -> Path | None:
    """A nice flower photo from Wikimedia (Echo's existing image search; only its own allowed image hosts), saved under data/greetings/pics. None if anything fails."""
    try:
        from core import imagesearch
        for item in imagesearch.lookup(rand(FLOWERS) + " flower", limit=6):
            url = item["image"]
            if not imagesearch.allowed_image(url) or not url.lower().split("?")[0].endswith((".jpg", ".jpeg", ".png")):
                continue
            data = fetch(url) if fetch else __import__("httpx").get(url, headers=imagesearch.UA, timeout=20).content
            if len(data) < 8000:
                continue
            d = root / "data" / "greetings" / "pics"
            d.mkdir(parents=True, exist_ok=True)
            p = d / (time.strftime("%Y%m%d-%H%M%S") + (".png" if url.lower().split("?")[0].endswith(".png") else ".jpg"))
            p.write_bytes(data)
            for old in sorted(d.iterdir())[:-20]:                # keep the last 20 only
                old.unlink(missing_ok=True)
            return p
    except Exception:  # noqa: BLE001
        return None
    return None


def send_recognition(root: Path = ROOT, who_name: str = "", now: float | None = None, phone=None, ask=_ask, fetch=None, rand=random.random) -> dict | None:
    """The text sent right after the camera recognised the owner or the loved one and nodded: a greeting for the time of day ("good morning ..."), Echo's own words, sometimes with a flower picture.
    Once per person per part of the day (morning / midday / afternoon / evening), never in the quiet hours, only to THEIR own phone, and only if they have not switched greetings off.
    the loved one's text also needs her go-ahead (config/greetings.json loved_one_ok + her number). Returns what happened, or None if nothing was due. Never raises."""
    try:
        key = PEOPLE.get(who_name)
        now = now or time.time()
        cfg = settings(root)
        if not key or not cfg["enabled"] or quiet(now, cfg) or not is_on(root, key):
            return None
        part, today = daypart(now), time.strftime("%Y-%m-%d", time.localtime(now))
        st = _state(root)
        done = st.setdefault("parts", {})
        done.update({d: v for d, v in done.items() if d >= time.strftime("%Y-%m-%d", time.localtime(now - 3 * 86400))})
        mine = done.setdefault(today, {}).setdefault(key, [])
        if part in mine:
            return None
        mine.append(part)                                                    # claimed first: a failure never makes a second text
        _save(root, st)
        number = str(cfg["owner_to"] if key == "owner" else cfg["loved_one_to"] if cfg["loved_one_ok"] else "").strip()
        when = time.strftime("%-I:%M %p", time.localtime(now))
        g = compose(who_name, part, when, [r.get("text", "") for r in st.get("recent", []) if r.get("who") == who_name], ask)
        text = g["text"] if key == "owner" or re.search(r"\bEcho\b", g["text"]) else g["text"] + " - Echo"
        rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)), "who": who_name, "part": part, "text": text, "why": "recognised by the camera"}
        if not number:
            _log(root, {**rec, "sent": False, "why": "the loved one's greetings are off" if key == "loved_one" else "no number"})
            return {**rec, "sent": False}
        pic = flower_picture(root, fetch) if g["flowers"] and rand() < cfg["picture_chance"] * 2 else None
        if phone is None:
            from echolink.macphone import MacPhone
            phone = MacPhone(root / "data" / "calls")
        phone.text(key, who_name, number, text, image=pic) if pic else phone.text(key, who_name, number, text)
        st = _state(root)
        st["recent"] = (st.get("recent", []) + [{"who": who_name, "text": g["text"], "at": now}])[-20:]
        _save(root, st)
        _log(root, {**rec, "sent": True, "picture": bool(pic)})
        return {**rec, "sent": True, "picture": bool(pic)}
    except Exception as e:  # noqa: BLE001
        try:
            _log(root, {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "sent": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
        except Exception:  # noqa: BLE001
            pass
        return None


def run_once(root: Path = ROOT, now: float | None = None, phone=None, ask=_ask, fetch=None, rand=random.random) -> dict | None:
    """Look for a sighting that deserves a greeting and send it. Returns what happened (or None). Never raises."""
    try:
        now = now or time.time()
        cfg = settings(root)
        if not cfg["enabled"] or quiet(now, cfg):
            return None
        st = _state(root)
        c = pick([x for x in candidates(root, now, cfg) if is_on(root, PEOPLE[x["who"]])], st, cfg, now, rand)
        _save(root, st) if st else None
        if c is None:
            return None
        key = PEOPLE[c["who"]]
        number = str(cfg["owner_to"] if key == "owner" else cfg["loved_one_to"] if cfg["loved_one_ok"] else "").strip()
        part, when = daypart(now), time.strftime("%-I:%M %p", time.localtime(now))
        g = compose(c["who"], part, when, [r.get("text", "") for r in st.get("recent", []) if r.get("who") == c["who"]], ask)
        text = g["text"] if re.search(r"\bEcho\b", g["text"]) or key == "owner" else g["text"] + " - Echo"      # the loved one's text comes from the owner's phone number: say who it is from
        rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)), "who": c["who"], "view": c["view"], "part": part, "text": text}
        want_pic = g["flowers"] and rand() < cfg["picture_chance"] * 2          # his own choice, trimmed by the picture-chance setting
        if not number:
            _log(root, {**rec, "sent": False, "why": "no number for this person yet" if key == "loved_one" and cfg["loved_one_ok"] else "the loved one's greetings are off" if key == "loved_one" else "no number"})
            st.setdefault("last", {})[key] = now                      # still counts, so it doesn't retry every minute
            _save(root, st)
            return {**rec, "sent": False}
        pic = flower_picture(root, fetch) if want_pic else None
        if phone is None:
            from echolink.macphone import MacPhone
            phone = MacPhone(root / "data" / "calls")
        phone.text(key, c["who"], number, text, image=pic) if pic else phone.text(key, c["who"], number, text)
        st.setdefault("last", {})[key] = now
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        counts = st.setdefault("day", {}).setdefault(day, {})
        counts[key] = int(counts.get(key, 0)) + 1
        st["day"] = {k: v for k, v in st["day"].items() if k >= time.strftime("%Y-%m-%d", time.localtime(now - 3 * 86400))}
        st["recent"] = (st.get("recent", []) + [{"who": c["who"], "text": g["text"], "at": now}])[-20:]
        _save(root, st)
        _log(root, {**rec, "sent": True, "picture": bool(pic)})
        return {**rec, "sent": True, "picture": bool(pic)}
    except Exception as e:  # noqa: BLE001
        try:
            _log(root, {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "sent": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
        except Exception:  # noqa: BLE001
            pass
        return None
