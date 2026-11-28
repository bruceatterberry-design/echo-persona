"""Weather warnings and emergency notices for home, from the National Weather Service (free, official, no key).
Only the town's coordinates are sent, nothing about the owner."""
from __future__ import annotations

import re
import time

import httpx

HOME = {"name": "Riverside, KY", "lat": 36.5043, "lon": -88.8742}
UA = {"User-Agent": "EchoAssistant/1.0 (personal assistant; weather alerts)", "Accept": "application/geo+json"}
_cache: dict = {}
URGENT = {"Extreme": 0, "Severe": 1, "Moderate": 2, "Minor": 3, "Unknown": 4}


def active(http=None) -> list[dict]:
    """[{"event", "severity", "headline", "area", "ends", "text", "instruction"}] most severe first. Raises on network errors."""
    if _cache.get("a") and time.time() - _cache["a"][0] < 180:
        return _cache["a"][1]
    r = (http or httpx).get("https://api.weather.gov/alerts/active", params={"point": f"{HOME['lat']},{HOME['lon']}"},
                            headers=UA, timeout=15)
    r.raise_for_status()
    out = []
    for f in r.json().get("features", []):
        p = f.get("properties", {})
        out.append({"event": p.get("event", "Alert"), "severity": p.get("severity", "Unknown"),
                    "headline": (p.get("headline") or p.get("event") or "")[:200], "area": (p.get("areaDesc") or "")[:160],
                    "ends": (p.get("ends") or p.get("expires") or "")[:16],
                    "text": re.sub(r"\s+", " ", p.get("description") or "")[:900],
                    "instruction": re.sub(r"\s+", " ", p.get("instruction") or "")[:400]})
    out.sort(key=lambda a: URGENT.get(a["severity"], 4))
    _cache["a"] = (time.time(), out)
    return out


def spoken(alerts: list[dict]) -> str:
    if not alerts:
        return f"There are no weather alerts for {HOME['name']} right now."
    n = len(alerts)
    first = alerts[0]
    s = f"There {'is' if n == 1 else 'are'} {n} weather alert{'s' if n > 1 else ''} for {HOME['name']}. {first['headline']}."
    if first["instruction"]:
        s += " " + re.split(r"(?<=[.!?])\s+", first["instruction"])[0]
    return s


def note(alerts: list[dict]) -> str:
    """For Echo's own answer to a weather question: always says what is in force (or that nothing is)."""
    if not alerts:
        return f"[Official National Weather Service check just now: no weather alerts are in effect for {HOME['name']}.]"
    lines = "; ".join(f"{a['event']} ({a['severity']}): {a['headline']}" for a in alerts[:3])
    return (f"[Official National Weather Service alerts in effect now for {HOME['name']}: {lines}. Tell him about these "
            f"first, plainly, then answer what he asked.]")
