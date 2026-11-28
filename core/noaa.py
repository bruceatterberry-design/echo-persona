"""NOAA / National Weather Service weather for home (api.weather.gov: free, official, no key, nothing about the owner is sent).

get() -> the same shape the weather card has always had (place, now, hours, days, alerts) PLUS: an emoji symbol for every condition,
the observing station, the NOAA radar image and the radar page to open. Current conditions come from the nearest station that has a
usable report (KPAH Paducah, then KCGI, KHKA, KHOP), the week from the NWS forecast grid, the hours from the hourly grid.
Anything missing raises, and the caller falls back to Open-Meteo (echolink/panel.py), so the card never goes blank.
"""
from __future__ import annotations

import re
import time
from datetime import datetime

import httpx

from core.alerts import HOME

UA = {"User-Agent": "EchoAssistant/1.0 (personal assistant; weather)", "Accept": "application/geo+json"}
API = "https://api.weather.gov"
_cache: dict = {}

# "how's the weather", "what are the current weather conditions", "current conditions", "what's it like outside", "forecast", "radar"
ASK = re.compile(r"\b(?:how(?:'?s|\s+is|\s+are)\s+(?:the\s+)?weather|what(?:'?s|\s+is|\s+are|\s+will)\s+(?:the\s+)?(?:current\s+|today'?s\s+)?"
                 r"(?:weather|forecast|temperature)|(?:what(?:'?s|\s+is|\s+are)\s+(?:the\s+)?)?current\s+(?:weather\s+)?conditions|conditions\s+(?:outside|right\s+now)|current\s+weather|"
                 r"weather\s+(?:report|conditions|today|outside|right now)|what(?:'?s|\s+is)\s+it\s+like\s+outside|"
                 r"(?:check|see|show|give\s+me|look\s+at)\s+(?:me\s+)?(?:the\s+)?(?:weather|forecast|radar)|"
                 r"(?:weather\s+)?radar|how\s+(?:hot|cold|warm)\s+is\s+it|is\s+it\s+(?:going\s+to\s+)?(?:rain|snow)(?:ing)?)\b", re.I)


def is_weather_ask(text: str) -> bool:
    return bool(ASK.search((text or "").replace("’", "'")))


def compass(deg) -> str:
    """Wind direction in degrees (where it blows FROM) → 'southwest'."""
    if deg is None:
        return ""
    names = ["north", "north-northeast", "northeast", "east-northeast", "east", "east-southeast", "southeast", "south-southeast",
             "south", "south-southwest", "southwest", "west-southwest", "west", "west-northwest", "northwest", "north-northwest"]
    return names[int((float(deg) % 360) / 22.5 + 0.5) % 16]


def symbol(text: str, night: bool = False) -> str:
    t = (text or "").lower()
    for words, sym in (("thunder", "⛈️"), ("tornado", "🌪️"), (("snow", "flurr", "blizzard", "wintry"), "❄️"), (("sleet", "freezing", "ice"), "🌨️"),
                       (("rain", "shower", "drizzle"), "🌧️"), (("fog", "mist", "haze", "smoke"), "🌫️")):
        if isinstance(words, str):
            words = (words,)
        if any(w in t for w in words):
            return sym
    if "windy" in t or "breezy" in t:
        return "💨"
    if "partly" in t or "scattered" in t or "few clouds" in t:
        return "⛅" if not night else "☁️"
    if "mostly cloudy" in t or "cloudy" in t or "overcast" in t:
        return "☁️"
    if "mostly sunny" in t or "mostly clear" in t or "fair" in t:
        return "🌤️" if not night else "🌙"
    if "sunny" in t or "clear" in t:
        return "☀️" if not night else "🌙"
    return "🌡️"


def _get(http, url: str) -> dict:
    r = http.get(url, headers=UA, timeout=15)
    r.raise_for_status()
    return r.json()


def _f(c):
    return None if c is None else c * 9 / 5 + 32


def _mph(v, unit: str):
    if v is None:
        return None
    return v * (0.621371 if "km_h" in unit else 2.23694 if "m_s" in unit else 1.0)


def _grid(http) -> dict:
    if _cache.get("grid") and time.time() - _cache["grid"][0] < 86400:
        return _cache["grid"][1]
    p = _get(http, f"{API}/points/{HOME['lat']},{HOME['lon']}")["properties"]
    g = {"forecast": p["forecast"], "hourly": p["forecastHourly"], "stations": p["observationStations"], "radar": p.get("radarStation") or "KPAH",
         "city": p["relativeLocation"]["properties"]["city"]}
    _cache["grid"] = (time.time(), g)
    return g


def _observation(http, g: dict) -> dict | None:
    for s in _get(http, g["stations"])["features"][:4]:
        sid = s["properties"]["stationIdentifier"]
        try:
            o = _get(http, f"{API}/stations/{sid}/observations/latest")["properties"]
        except Exception:  # noqa: BLE001
            continue
        if o.get("temperature", {}).get("value") is not None and o.get("textDescription"):
            o["_station"] = sid
            return o
    return None


def _local(iso: str, fmt: str) -> str:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime(fmt)


def _days(periods: list[dict]) -> list[dict]:
    groups: dict[str, dict] = {}
    for p in periods:
        d = groups.setdefault(p["startTime"][:10], {"hi": None, "lo": None, "sky": "", "rain": 0, "night_only": True, "date": p["startTime"][:10]})
        pop = (p.get("probabilityOfPrecipitation") or {}).get("value") or 0
        d["rain"] = max(d["rain"], int(pop))
        if p["isDaytime"]:
            d["hi"], d["sky"], d["night_only"] = round(p["temperature"]), p["shortForecast"], False
        else:
            d["lo"] = round(p["temperature"])
            d["sky"] = d["sky"] or p["shortForecast"]
    out = []
    for i, (date, d) in enumerate(groups.items()):
        label = "Today" if i == 0 else datetime.strptime(date, "%Y-%m-%d").strftime("%a")
        if i == 0 and d["night_only"]:
            label = "Tonight"
        first = d["sky"].split(" then ")[0]          # "Mostly Sunny then Chance Rain Showers" with an 11% chance is still a sunny day
        out.append({"day": label, "hi": d["hi"], "lo": d["lo"], "sky": d["sky"], "emoji": symbol(d["sky"] if d["rain"] >= 40 else first), "rain": d["rain"]})
    return out[:7]


def get(http=None, with_alerts: bool = True) -> dict:
    """Current conditions, hours, week and radar from NOAA. Cached 5 minutes (alerts are always checked fresh)."""
    if not _cache.get("w") or time.time() - _cache["w"][0] > 300:
        http = http or httpx.Client(timeout=15)
        g = _grid(http)
        obs = _observation(http, g)
        if obs is None:
            raise RuntimeError("no NOAA station report")
        week = _get(http, g["forecast"])["properties"]["periods"]
        hourly = _get(http, g["hourly"])["properties"]["periods"]
        night = "/night/" in (obs.get("icon") or "")
        t = _f(obs["temperature"]["value"])
        feels = _f((obs.get("windChill") or {}).get("value")) or _f((obs.get("heatIndex") or {}).get("value")) or t
        wind = _mph((obs.get("windSpeed") or {}).get("value"), (obs.get("windSpeed") or {}).get("unitCode", ""))
        sky = obs["textDescription"]
        out = {"place": HOME["name"], "source": "NOAA National Weather Service",
               "now": {"temp": round(t), "feels": round(feels), "sky": sky, "emoji": symbol(sky, night), "wind": round(wind or 0),
                       "wind_from": compass((obs.get("windDirection") or {}).get("value")) if (wind or 0) >= 1 else "",
                       "humidity": round((obs.get("relativeHumidity") or {}).get("value") or 0)},
               "observed": _local(obs["timestamp"], "%-I:%M %p"), "station": obs["_station"],
               "hours": [{"time": _local(h["startTime"], "%-I %p"), "temp": round(h["temperature"]), "sky": h["shortForecast"],
                          "emoji": symbol(h["shortForecast"], not h["isDaytime"]),
                          "rain": int((h.get("probabilityOfPrecipitation") or {}).get("value") or 0)} for h in hourly[:12:2]],
               "days": _days(week),
               "radar": {"station": g["radar"], "image": f"https://radar.weather.gov/ridge/standard/{g['radar']}_0.gif",
                         "page": f"https://radar.weather.gov/station/{g['radar'].lower()}/standard", "label": f"NOAA radar · {g['city']}, KY"}}
        _cache["w"] = (time.time(), out)
    out = dict(_cache["w"][1])
    if with_alerts:
        try:
            from core import alerts
            out["alerts"] = alerts.active()
        except Exception:  # noqa: BLE001
            out["alerts"] = None
    return out
