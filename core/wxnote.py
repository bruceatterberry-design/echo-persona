"""A weather question is answered from the same forecast the weather card shows (Open-Meteo, about 0.7 s), not by opening The Weather
Channel in an invisible Chrome and reading the page (many seconds). The official NWS warnings are added separately (core/alerts.py).
Reading the Weather Channel page still happens when he asks about that page ("what do you see on the weather channel?")."""
from __future__ import annotations


def note(w: dict) -> str:
    n = w["now"]
    wind = f"wind from the {n['wind_from']} at {n['wind']} mph" if n.get("wind_from") else f"wind {n['wind']} mph"
    hours = "; ".join(f"{h['time']} {h['temp']}° {h['sky'].lower()}, {h['rain']}% rain" for h in w.get("hours", [])[:5])
    def hl(d):
        return " ".join(x for x in ((f"high {d['hi']}°" if d.get("hi") is not None else ""), (f"low {d['lo']}°" if d.get("lo") is not None else "")) if x)
    days = "; ".join(f"{d['day']} {hl(d)} {d['sky'].lower()}, {d['rain']}% rain" for d in w.get("days", [])[:5])
    return (f"[Weather for {w['place']} just now, from NOAA, the National Weather Service. Answer from this; don't search or open a web page. "
            f"Now ({('observed ' + w['observed'] + ' at ' + w['station'] + ', ') if w.get('station') else ''}the most recent report): {n['sky'].lower()}, {n['temp']}°F, feels like {n['feels']}°, {wind}, humidity {n['humidity']}%. "
            f"Next hours: {hours}. Coming days: {days}. Answer only what he asked, in a few plain sentences, and say wind directions "
            f"in words (southwest, never SW).]")
