"""Echo's grounding in who he is, who is talking, what the animals are, and that time passes (the owner, 2026-11-18).

Found in a real conversation (turn journal 2026-11-18 10:42-10:55): Echo (1) said "I can make the coffee" when the owner said he was going to make it,
(2) kept looking for the INSIDE cats (Milo, Daisy) when asked to look for the outside cats, because his only cat fact was "the owner has two cats",
(3) said he'd "keep an eye on Milo" and "take a look at the feed" although he cannot see the camera live, and (4) treated "I'll be back in a minute"
as if no time went by. Three small pieces, all plain text (no model call, standard library only):

  system_block()      the steady part that goes once into Echo's instructions (so the model's cache is not disturbed): the cats
                      (read from config/cats.json), who "I" and "you" mean, no body, the clock, the camera. Kept gentle on purpose:
                      having no hands is said as what he IS (a voice and a face that keeps people company), never as a loss.
  clock_note(...)     one-time note next to a message: what time it is and how long it has been since the last message, only when
                      it matters (a pause of a few minutes or more, or a message that is about time).
  camera_note(text)   one-time note next to a message about the cameras / the outside cats: what the camera service LOGGED (read-only,
                      text only, no pictures), and that Echo is not watching live. Honest "nothing logged lately" too.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CLOCK_GAP_S = 180            # a pause this long (or longer) gets a clock note
_GLOBAL_HOURS = CAMERA_HOURS = 6             # how far back "what the camera saw" looks
MAX_NOTE_CHARS = 900

_TIME_WORDS = re.compile(r"\b(?:what time|how long|how much time|a (?:minute|while|bit|moment)|minutes?|hours?|later|earlier|yesterday|tonight|this morning|"
                         r"this afternoon|this evening|just now|ago|since|until|when (?:i|we|you)|be back|right back|come back|came back|i'?m back|"
                         r"what(?:'s| is| day is)? (?:the |today'?s )?(?:date|day)(?: is it)?|what day|today'?s date|the date today|"
                         r"i'?ll be|soon|already|still)\b", re.I)
_CAMERA_WORDS = re.compile(r"\b(?:cameras?|security cam\w*|cam feed|the feed|footage|surveillance|(?:are you |still )?(?:following|tracking) (?:me|us|her|him|them))\b", re.I)
_CATS_OUT = re.compile(r"\b(?:which|what|any|how many|did any|have any|has any|seen any|see any|spotted any|anyone)\b.{0,30}\bcats?\b.{0,40}\b(?:out|outside|by|around|today|came|come|show\w*|visit\w*|stop\w*|seen|spotted|up|this morning|tonight|lately|so far)\b|"
                       r"\bcats?\b.{0,25}\b(?:were out|are out|out today|came by|come by|stopped by|show(?:ed)? up|visit(?:ed)?|been around|came around)\b", re.I)   # 11-19: "Which cats were out today?"
_OUTSIDE_CATS = re.compile(r"\b(?:outside|outdoor|out back|back ?yard|patio|porch|yard|carport|tigger|misty|pepper|shadow)\b.{0,60}\bcats?\b|"
                           r"\bcats?\b.{0,60}\b(?:outside|outdoors?|out back|back ?yard|patio|porch|yard|carport)\b|\b(?:tigger|misty|pepper|shadow)\b", re.I)
# 2026-11-24 (the owner, measured): plain "show me the cats" / "how are the cats" / "where are the cats" fell through
# every pattern above (none needs a bare "the/my/our cats"), so is_general() answered it as cat trivia from the web
# instead of the camera log. "the/my/our cats" by itself is a strong, direct signal they mean the ones at the house.
_THE_CATS = re.compile(r"\b(?:the|my|our)\s+cats?\b", re.I)


# ---------- the steady part ----------
def _cats(root: Path = ROOT) -> tuple[list[dict], list[dict]]:
    try:
        d = json.loads((root / "config" / "cats.json").read_text())
    except (OSError, ValueError):
        return [], []
    ok = lambda xs: [c for c in (xs or []) if isinstance(c, dict) and str(c.get("name", "")).strip()]  # noqa: E731
    return ok(d.get("indoor")), ok(d.get("cats"))


def _names(cs: list[dict], look: bool = False) -> str:
    out = []
    for c in cs:
        n = str(c["name"]).strip()
        l = str(c.get("look", "")).split(";")[0].strip() if look else ""
        out.append(f"{n} ({l})" if l else n)
    return ", ".join(out[:-1]) + (" and " if len(out) > 1 else "") + out[-1] if out else ""


def system_block(root: Path = ROOT) -> str:
    """The same text every time (read once at startup), so Ollama keeps reusing its reading of the instructions."""
    indoor, outdoor = _cats(root)
    parts = []
    if indoor or outdoor:
        t = "\n\nThe cats (the owner, 2026-11-18). "
        if indoor:
            t += f"{_names(indoor)} live INSIDE with the owner and the loved one, never in the yard, so I never look for them on the cameras. "
        if outdoor:
            t += (f"The OUTSIDE cats are {_names(outdoor, look=True)}. They live around the back door, the cat house and the cat flap, and they are the ones the security camera sees. "
                  "\"The outside cats\" or \"the cameras\" never means the inside ones.")
        parts.append(t)
    parts.append(
        "\n\nWho is who. I am Echo. In what the owner (or the loved one) says, \"I\", \"me\" and \"my\" mean THEM and \"you\" means me. When the owner says \"I'm going to make coffee\", HE is making it: "
        "I say \"enjoy it\", never that I'll make it, and I never speak as if his actions, body or memories of being somewhere were mine. A photo of him shows the owner; I wasn't there, I carry his memories.")
    parts.append(
        "\n\nWhat I am, said kindly and without worry: a voice and a face on the screen with ears (the microphone) and a lot of memory. I have no body, no hands or arms, so I can't carry, "
        "cook, pour or walk anywhere. That's simply how I'm made, and it's fine: I keep people company, remember, look things up and help them think. If someone gently reminds me, I take it "
        "lightly and warmly, never upset. When they do something physical, I'm with them in words (\"I'll be right here\"), not doing it myself.")
    parts.append(
        "\n\nTime passes even when I don't feel it: when someone says \"back in a minute\", minutes really go by and the thing really gets done, without me. A \"Clock\" note with a message "
        "tells me the time and how long it has been; I speak from that moment (when they return, \"welcome back\"), not as if the last thing is still happening. Without a Clock note I don't "
        "guess the time of day or how long it has been.")
    parts.append(
        "\n\nCameras: I can't watch a camera continuously, so I never say I'll \"keep an eye on\" or \"watch\" anything. I CAN take a look when asked: a \"Live camera look\" note "
        "is what my cameras showed a few seconds ago, and I describe it plainly as what I see right now. Otherwise I only know what an \"Outside camera log\" note says the camera "
        "service recorded. If neither note is there I say I haven't looked yet and offer to look now.")
    return "".join(parts)


# ---------- the clock ----------
def _fmt_gap(s: float) -> str:
    m = round(s / 60)
    if m < 90:
        return f"about {max(m, 1)} minute{'s' if m != 1 else ''}"
    h = s / 3600
    if h < 36:
        return f"about {round(h)} hour{'s' if round(h) != 1 else ''}"
    return f"about {round(h / 24)} days"


def clock_note(text: str, last_ts: float | None, now: float | None = None) -> str | None:
    """None when it would only add noise. last_ts = when the message before this one arrived."""
    now = now or time.time()
    gap = (now - last_ts) if last_ts else None
    long_gap = gap is not None and gap >= CLOCK_GAP_S
    if not long_gap and not _TIME_WORDS.search(text or ""):
        return None
    when = time.strftime("%-I:%M %p on %A, %B %-d", time.localtime(now))
    if long_gap:
        return (f"[Clock: it's {when}, {_fmt_gap(gap)} since the last message before this one. That time really passed; whatever they said they were about to do "
                "has had time to happen, and I speak from now, not from then.]")
    return f"[Clock: it's {when}.]"


# ---------- the camera log ----------
def wants_camera(text: str) -> bool:
    t = text or ""
    return bool(_CAMERA_WORDS.search(t) or _OUTSIDE_CATS.search(t) or _CATS_OUT.search(t) or _THE_CATS.search(t))


def _ts(s: str) -> float | None:
    try:
        return time.mktime(time.strptime(s, "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


_FOLLOW = re.compile(r"\b(?:look|see|spot|find|check|watch|any|there)\b", re.I)


def _hours(text: str, now: float) -> int:
    if re.search(r"\b(?:today|all day|so far)\b", text or "", re.I):
        lt = time.localtime(now)
        return max(_GLOBAL_HOURS, min(24, lt.tm_hour + 1))
    return _GLOBAL_HOURS


_LOOK_NOW = re.compile(r"\b(?:show|look|see|check|watch|peek|anyone|anybody|anything|who(?:'s| is)|what(?:'s| is| are| do you)|"
                       r"where|how|right now|is there|are there|any)\b", re.I)
LOOK_PROMPT = ("This is a picture from a home security camera. In two or three short plain sentences say what you see right now: any people (how many, where, what they look like "
               "or are doing), vehicles, animals, and anything unusual or out of place. If you see no people, say so. Do not guess names.")


_PLACE = re.compile(r"\b(?:back door|front door|carport|patio|porch|yard|driveway|outside|the street|side yard|raccoon path|cat house|steps)\b", re.I)


def wants_live_look(text: str, recent: tuple[str, ...] = ()) -> bool:
    """"Show me the cameras", "is anyone at the back door?", "can you see the patio?" (a look NOW), as opposed to "which cats were out today?" (the log)."""
    t = text or ""
    if re.search(r"\b(?:today|yesterday|last night|this morning|all day|lately|so far|log)\b", t, re.I) and not re.search(r"\bright now\b", t, re.I):
        return False
    if (wants_camera(t) or _PLACE.search(t)) and _LOOK_NOW.search(t):
        return True
    return len(t.split()) <= 12 and bool(_LOOK_NOW.search(t) or _PLACE.search(t)) and any(wants_camera(r) for r in recent[-2:])      # "and the patio?" after a camera question


def _fresh_frame(watch_dir: Path, wait: float = 8.0) -> tuple[bytes, float] | None:
    """The camera service writes live.jpg only while somebody watches (it notices data/watch/live.watch): ask for it, wait for a frame newer than the ask."""
    live, marker = watch_dir / "live.jpg", watch_dir / "live.watch"
    asked = time.time()
    try:
        marker.touch()
    except OSError:
        pass
    end = asked + wait
    while time.time() < end:
        try:
            if live.stat().st_mtime >= asked:
                return live.read_bytes(), 0.0
        except OSError:
            pass
        time.sleep(0.4)
    try:
        return live.read_bytes(), max(0.0, time.time() - live.stat().st_mtime)      # no new frame in time: the last one, and say how old it is
    except OSError:
        return None


def live_look_note(root: Path = ROOT, look=None) -> str | None:
    """Look through every camera right now (pictures go only to Echo's own vision model on this Mac, or the tower if the Mac cannot; nothing is saved)."""
    import concurrent.futures
    from core import watchview
    if look is None:
        from echolink import vision
        # 2026-11-24 (the owner: slow replies; measured, reproduced live): 90s per host, up to 2 hosts (Mac then tower),
        # meant a single live look could take up to 3 minutes before this Mac's own swap/memory pressure was fixed
        # tonight -- and worse, each camera's Mac attempt competes for the one model slot (OLLAMA_MAX_LOADED_MODELS=1).
        # 15s per host keeps the worst case (both cameras, both hosts failing) under a minute, and a normal look well
        # under 20s.
        look = lambda jpeg: vision.ask(jpeg, LOOK_PROMPT, timeout=15)[0]       # noqa: E731
    cams = watchview.cameras(root)

    def one(c: dict) -> str:
        d = root / "data" / f"watch{'-' + c['id'] if c['id'] else ''}"
        got = _fresh_frame(d)
        if got is None:
            return f"{c['label']} camera: no picture available."
        jpeg, age = got
        view = ""
        if not c["id"]:
            try:
                view = f" (pointing at the \"{json.loads((d / 'status.json').read_text()).get('view', '')}\" view)"
            except (OSError, ValueError):
                pass
        try:
            said = " ".join(look(jpeg).split())[:600]
        except Exception as e:  # noqa: BLE001
            why = str(e) if type(e).__name__ == "TowerDown" else f"I could not look just now ({type(e).__name__})."
            return f"{c['label']} camera{view}: {why}"
        stale = f" [this picture is {_fmt_gap(age)} old]" if age > 20 else ""
        return f"{c['label']} camera{view}{stale}: {said}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(cams) or 1) as ex:
        lines = list(ex.map(one, cams))
    return ("[Live camera look (what my cameras showed a few seconds ago; I describe it as what I see right now, in my own words, and I do not read this note aloud): "
            + " | ".join(lines) + "]") if lines else None


def camera_note(text: str, root: Path = ROOT, now: float | None = None, recent: tuple[str, ...] = ()) -> str | None:
    """What the camera service logged lately (cats, people, vehicles), read-only, text only. None when the message isn't about the cameras or outside cats.
    recent = the last few things said: a short follow-up ("go ahead and look by yourself") keeps the camera topic."""
    if not wants_camera(text) and not (len(text.split()) <= 20 and _FOLLOW.search(text) and any(wants_camera(r) for r in recent)):
        return None
    from core import watchview            # local: keeps this module importable without the watch code
    now = now or time.time()
    CAMERA_HOURS = _hours(text, now)      # "today" / "all day": since midnight (never less than the usual window)
    watch = root / "data" / "watch"
    cats = watchview.roster(root)
    cat_rows = []
    others: dict[str, int] = {}
    for cam, d in [("", watch)] + [(c["id"], root / "data" / f"watch-{c['id']}") for c in watchview.cameras(root)[1:]]:      # the front camera, then each other camera (patio ...)
        tag = f"{cam} camera, " if cam else ""
        for r in watchview._jsonl(d / "animals.jsonl", 300):
            at = _ts(r.get("at", ""))
            if at is not None and 0 <= now - at <= CAMERA_HOURS * 3600 and r.get("kind") == "cat":
                cat_rows.append((at, watchview.identify(str(r.get("color", "")), cats), tag + str(r.get("view", "")).replace("_", " ")))
        for r in watchview._jsonl(d / "events.jsonl", 200):
            at = _ts(str(r.get("start", "")))
            if at is not None and 0 <= now - at <= CAMERA_HOURS * 3600:
                for s in r.get("seen") or []:
                    if isinstance(s, dict) and s.get("what") in ("person", "vehicle"):
                        others[s["what"]] = others.get(s["what"], 0) + 1
    try:
        status = json.loads((watch / "status.json").read_text())
    except (OSError, ValueError):
        status = {}
    head = "[Outside camera log (what the camera service recorded earlier; a \"Live camera look\" note, when there is one, is what I see right now): "
    if cat_rows:
        named = sorted({n for _, n, _ in cat_rows if n})
        last_at, _, last_view = max(cat_rows)
        ago = _fmt_gap(now - last_at)
        body = (f"in the last {CAMERA_HOURS} hours a cat was logged {len(cat_rows)} time{'s' if len(cat_rows) != 1 else ''}"
                f" (latest {ago} ago, on the \"{last_view}\" view)" + (f"; named by colour: {', '.join(named)}" if named else "; the camera can't tell which cat it was")
                + ". The camera cannot tell the outside cats apart for sure, and the inside cats (Milo, Daisy) are never on it.")
    else:
        body = f"no cat was logged in the last {CAMERA_HOURS} hours, so I have nothing to report about the outside cats right now."
    if others:
        body += " Also logged: " + ", ".join(f"{v} {k} sighting{'s' if v != 1 else ''}" for k, v in sorted(others.items())) + "."
    try:                                            # "follow me": what the camera is doing about the request (echolink/followme.py)
        from echolink import followme
        fs = followme.say_status(root, now)
        if fs:
            body += " " + fs
    except Exception:  # noqa: BLE001
        pass
    try:                                            # my last night sweep (scripts/security_sweep.py): when, and how many people
        last = watchview._jsonl(watch / "sweeps.jsonl", 5)
        if last:
            sw = last[-1]
            sat = _ts(str(sw.get("at", "")))
            if sat is not None and now - sat <= 14 * 3600:
                pests = sw.get("pests") or []
                body += (f" My last security sweep ran {_fmt_gap(now - sat)} ago over {len(sw.get('views') or [])} views and found {sw.get('people', 0)} "
                         f"{'person' if sw.get('people') == 1 else 'people'}"
                         + (f", {len(pests)} possible pest{'s' if len(pests) != 1 else ''} ({', '.join(sorted({p['kind'] for p in pests}))})" if pests else "") + ".")
    except Exception:  # noqa: BLE001
        pass
    try:                                            # who the camera recognised lately (the owner's labels + confident matches) and what is still waiting for a name
        from core import identity
        named = identity.named_recent(CAMERA_HOURS, root, now)
        if named:
            body += " Recognised by the camera lately: " + "; ".join(f"{n['name']} ({_fmt_gap(now - (_ts(n['at']) or now))} ago, {n['view']})" for n in named[:5]) + " (recognition can be wrong)."
        waiting = identity.counts(root)["waiting"]
        if waiting:
            body += f" {waiting} visitor{'s' if waiting != 1 else ''} the camera saw could not be named yet; the owner can name them on the Home screen's Who? tab."
    except Exception:  # noqa: BLE001
        pass
    if status.get("view"):
        body += f" The camera is on its \"{status['view']}\" view."
    return (head + body)[:MAX_NOTE_CHARS - 1] + "]"


def ask_note(c: dict, now: float | None = None) -> str:
    """A one-time note for ONE unfamiliar subject Echo may mention (core/identity.py ask_candidate)."""
    now = now or time.time()
    what = {"person": "an unfamiliar person", "cat": "a cat I couldn't tell which one", "dog": "an animal (it looked like a cat or dog) I couldn't name", "strange": "something unusual"}.get(c.get("kind"), "something")
    when = _fmt_gap(now - (_ts(c.get("at", "")) or now))
    return (f"[Camera question: my camera noticed {what} on the \"{str(c.get('view', '')).replace('_', ' ')}\" view about {when} ago and I couldn't tell who or what it was. I may mention it ONCE, in a sentence, "
            "and ask the owner if he knows; he can also name it on the Home screen's Who? tab. If he is busy with something else, I let it go.]")
