"""Pictures from the web for "show me a picture of the Eiffel Tower" (the owner, 2026-11-11).

Wikipedia and Wikimedia Commons only: free, no key, stable, and every picture comes with a title, a short description
and a page to read. Only the subject the owner named is sent out, nothing about him. The tablet shows the pictures in its
right pane; it loads them through the Mac (echolink /v1/panel/webimage), which accepts Wikimedia addresses only."""
from __future__ import annotations

import re

import httpx

API = "https://en.wikipedia.org/w/api.php"
COMMONS = "https://commons.wikimedia.org/w/api.php"
UA = {"User-Agent": "EchoAssistant/1.0 (personal assistant; image lookup)"}
IMAGE_HOSTS = ("upload.wikimedia.org", "thumb.wikimedia.org", "images-assets.nasa.gov")   # + NASA's own image library (astronomy panes)

_VERB = r"(?:show|see|pull\s+up|bring\s+up|display|find|get|look\s+up|search\s+(?:for|up)|google|put\s+up|open)"
_PIC = r"(?:pictures?|photos?|photographs?|images?|pics?)"
_ASK = [
    re.compile(r"\b" + _VERB + r"\b[^.?!]*?\b" + _PIC + r"\s+(?:of|for|about)\s+(?P<q>[^.?!]{2,80})", re.I),
    re.compile(r"\b(?:what|how)\s+(?:does|do|did|would)\s+(?P<q>[^.?!]{2,60}?)\s+look\s+like\b", re.I),
    re.compile(r"\b" + _VERB + r"\s+(?:me\s+|us\s+)?(?:what\s+)?(?P<q>[^.?!]{2,60}?)\s+looks?\s+like\b", re.I),
]
# a picture of somebody or something in the owner's own life is handled by his photo collection, not the web
_PERSONAL = re.compile(r"\b(?:my|our|me|us|we|i|mine|you|your|echo|loved_one|owner|owner|mom|mother|father|wife|husband|"
                       r"milo|daisy|cats?|kids?|children|family|house|home|yard|tablet|screen|camera)\b", re.I)
_TRIM = re.compile(r"\b(?:please|for me|on (?:my|the) (?:tablet|screen)|on the (?:right|side)(?: pane| window)?|"
                   r"right now|real quick|if you can|thanks?|thank you)\b", re.I)
_LEAD = re.compile(r"^(?:an?|the|some|any)\s+", re.I)


def subject(text: str) -> str | None:
    """What to look for, if this asks for a picture of something out in the world; else None."""
    t = (text or "").replace("’", "'")
    for rx in _ASK:
        m = rx.search(t)
        if m:
            q = _LEAD.sub("", _TRIM.sub(" ", m.group("q"))).strip(" ,.?!'\"")
            q = re.sub(r"\s+", " ", q)
            if len(q) >= 3 and not _PERSONAL.search(q):
                return q
    return None


def _pages(params: dict, url: str = API) -> list[dict]:
    r = httpx.get(url, params={"action": "query", "format": "json", "redirects": 1, **params}, headers=UA, timeout=12)
    r.raise_for_status()
    pages = (r.json().get("query") or {}).get("pages") or {}
    return sorted(pages.values(), key=lambda p: p.get("index", 99))


def lookup(q: str, limit: int = 6) -> list[dict]:
    """[{"title", "image" (a Wikimedia address), "snippet", "url"}] best first. May be empty; raises on network errors."""
    out = []
    for p in _pages({"generator": "search", "gsrsearch": q, "gsrlimit": 8, "prop": "pageimages|extracts|info",
                     "piprop": "thumbnail", "pithumbsize": 900, "exintro": 1, "explaintext": 1, "exsentences": 3,
                     "exlimit": "max", "inprop": "url"}):
        img = (p.get("thumbnail") or {}).get("source")
        if img and img.lower().split("?")[0].endswith((".jpg", ".jpeg", ".png", ".webp")):
            snip = re.sub(r"\s*\([^()]*[ˈəɛʁ][^()]*\)", "", p.get("extract") or "")   # drop pronunciation brackets
            out.append({"title": p["title"], "image": img, "snippet": re.sub(r"\s+", " ", snip).strip()[:420],
                        "url": p.get("fullurl", "")})
    if len(out) < 3:   # more photos of the same thing, straight from Commons
        for p in _pages({"generator": "search", "gsrsearch": q, "gsrnamespace": 6, "gsrlimit": 6, "prop": "imageinfo",
                         "iiprop": "url|mime", "iiurlwidth": 900}, COMMONS):
            ii = (p.get("imageinfo") or [{}])[0]
            if ii.get("mime", "").startswith("image/") and ii.get("thumburl"):
                out.append({"title": re.sub(r"^File:|\.\w+$", "", p["title"]), "image": ii["thumburl"], "snippet": "",
                            "url": ii.get("descriptionurl", "")})
    seen, uniq = set(), []
    for o in out:
        if o["image"] not in seen:
            seen.add(o["image"])
            uniq.append(o)
    return uniq[:limit]


NASA_API = "https://images-api.nasa.gov/search"


def nasa_subject(text: str) -> str | None:
    """The space thing an astronomy question is about ("how far is Saturn from the sun" -> "saturn"), for NASA's picture library."""
    from core import tools
    found = [m.group(0).strip().lower() for m in tools._ASTRO.finditer(text or "")]
    generic = {"planet", "planets", "star", "stars", "orbit", "orbits", "universe", "cosmos", "astronomy", "astronomer", "astronauts", "astronaut",
               "rocket", "rockets", "spacecraft", "telescope", "telescopes", "the sun", "light-year", "light year", "light-years", "light years"}
    from core import tools
    specific = next((f for f in found if f not in generic), None)
    if specific is None and tools.is_sky_tonight(text or ""):
        return "night sky"          # "what astronomy events are on tonight": no one object, so NASA's night-sky pictures
    return specific or (found[0] if found else None)      # "Saturn" beats "planet"


_EVENT_WORDS = (("meteor|taurid|leonid|geminid|perseid|quadrantid|lyrid|orionid|shower", "meteor shower"), ("supermoon|full moon|full supermoon", "supermoon"),
                ("lunar eclipse", "lunar eclipse"), ("solar eclipse", "solar eclipse"), ("voyager", "Voyager"), ("comet", "comet"),
                ("conjunction|close together|apart", None), ("mercury", "Mercury"), ("venus", "Venus"), ("mars", "Mars"), ("jupiter", "Jupiter"),
                ("saturn", "Saturn"), ("uranus", "Uranus"), ("neptune", "Neptune"), ("space station|iss", "International Space Station"),
                ("aurora", "aurora"), ("milky way", "Milky Way"), ("moon", "Moon"))


def event_keywords(what: str, kind_hint: str = "") -> str:
    """A NASA picture search for one skywatching event ("Mars and Jupiter appear 1.2 degrees apart" -> "Mars Jupiter"; "Leonids" -> "meteor shower")."""
    t = (what or "").lower()
    planets = [name for pat, name in _EVENT_WORDS if name and name in ("Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune") and re.search(pat, t)]
    if len(planets) >= 2:
        return " ".join(planets[:2])
    for pat, name in _EVENT_WORDS:
        if name and re.search(pat, t):
            return name
    return "night sky"


def nasa_gallery_url(q: str) -> str:
    from urllib.parse import quote_plus
    return f"https://images.nasa.gov/search?q={quote_plus(q)}&media=image"


def nasa_lookup(q: str, limit: int = 6) -> list[dict]:
    """Pictures from NASA's Image and Video Library (images.nasa.gov, public, no key): [{"title", "image", "snippet", "url"}] best first."""
    r = httpx.get(NASA_API, params={"q": q, "media_type": "image", "page_size": 24}, headers=UA, timeout=12)
    r.raise_for_status()
    out = []
    for it in ((r.json().get("collection") or {}).get("items") or []):
        d = (it.get("data") or [{}])[0]
        href = ((it.get("links") or [{}])[0]).get("href", "")
        if not (href.startswith("https://images-assets.nasa.gov/image/") and d.get("nasa_id")):
            continue
        desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", d.get("description") or "")).strip()
        out.append({"title": (d.get("title") or q.title())[:90], "image": href, "snippet": desc[:320],
                    "url": f"https://images.nasa.gov/details/{d['nasa_id']}", "_rank": 0 if desc else 1})
    out.sort(key=lambda o: o["_rank"])          # the ones with a description first (they read better beside the answer)
    for o in out:
        o.pop("_rank")
    return out[:limit]


def allowed_image(url: str) -> bool:
    m = re.match(r"^https://([a-z0-9.-]+)/", url or "")
    return bool(m) and m.group(1) in IMAGE_HOSTS


def spoken(items: list[dict], q: str) -> str:
    """What Echo says: the name and the first sentence or two of what it is."""
    if not items:
        return f"I couldn't find a picture of {q}."
    first = items[0]
    snip = first.get("snippet") or ""
    sent = re.split(r"(?<=[.!?])\s+(?=[A-Z])", snip)
    info = " ".join(sent[:2]).strip()
    if len(info) > 260:
        info = sent[0][:260].rstrip()
    return (f"Here's {first['title']}. {info}" if info else f"Here are some pictures of {first['title']}.").strip()
