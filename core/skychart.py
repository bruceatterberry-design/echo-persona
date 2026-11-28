"""Where the sun, moon and planets are in the sky over home right now (2026-11-15, the owner: "show a pane depicting the horizon, a compass
direction and where the celestial objects are").

Plain Python, no packages: Paul Schlyter's low-precision orbital elements (planets good to ~1-2 arcminutes, the Moon with its main
perturbations to ~0.1 degree: plenty for a chart you read by eye). Positions are for HOME (core/alerts.py), in US Central time.
"""
from __future__ import annotations

import datetime as dt
import math
from zoneinfo import ZoneInfo

from core.alerts import HOME

TZ = ZoneInfo("America/Chicago")
R = math.radians
D = math.degrees

# name: (N, dN, i, di, w, dw, a, da, e, de, M, dM)   (degrees; d = days since 1999 Dec 31.0 UT)
_EL = {
    "Mercury": (48.3313, 3.24587e-5, 7.0047, 5.00e-8, 29.1241, 1.01444e-5, 0.387098, 0, 0.205635, 5.59e-10, 168.6562, 4.0923344368),
    "Venus":   (76.6799, 2.46590e-5, 3.3946, 2.75e-8, 54.8910, 1.38374e-5, 0.723330, 0, 0.006773, -1.302e-9, 48.0052, 1.6021302244),
    "Mars":    (49.5574, 2.11081e-5, 1.8497, -1.78e-8, 286.5016, 2.92961e-5, 1.523688, 0, 0.093405, 2.516e-9, 18.6021, 0.5240207766),
    "Jupiter": (100.4542, 2.76854e-5, 1.3030, -1.557e-7, 273.8777, 1.64505e-5, 5.20256, 0, 0.048498, 4.469e-9, 19.8950, 0.0830853001),
    "Saturn":  (113.6634, 2.38980e-5, 2.4886, -1.081e-7, 339.3939, 2.97661e-5, 9.55475, 0, 0.055546, -9.499e-9, 316.9670, 0.0334442282),
    "Uranus":  (74.0005, 1.3978e-5, 0.7733, 1.9e-8, 96.6612, 3.0565e-5, 19.18171, -1.55e-8, 0.047318, 7.45e-9, 142.5905, 0.011725806),
    "Neptune": (131.7806, 3.0173e-5, 1.7700, -2.55e-7, 272.8461, -6.027e-6, 30.05826, 3.313e-8, 0.008606, 2.15e-9, 260.2471, 0.005995147),
}
NASA = {"Sun": "https://science.nasa.gov/sun/", "Moon": "https://science.nasa.gov/moon/", "Mercury": "https://science.nasa.gov/mercury/",
        "Venus": "https://science.nasa.gov/venus/", "Mars": "https://science.nasa.gov/mars/", "Jupiter": "https://science.nasa.gov/jupiter/",
        "Saturn": "https://science.nasa.gov/saturn/", "Uranus": "https://science.nasa.gov/uranus/", "Neptune": "https://science.nasa.gov/neptune/"}
FACT = {"Sun": "Our star.", "Moon": "Earth's only natural satellite.", "Mercury": "Closest planet to the Sun; low in twilight when seen at all.",
        "Venus": "Brightest planet, the 'morning or evening star'.", "Mars": "The red planet.", "Jupiter": "Largest planet; bright and steady.",
        "Saturn": "The ringed planet; a steady yellowish point to the eye.", "Uranus": "Faint; binoculars help (just at the naked-eye limit).",
        "Neptune": "Needs a telescope."}
NAKED_EYE = {"Sun", "Moon", "Mercury", "Venus", "Mars", "Jupiter", "Saturn"}


def _jd(t: dt.datetime) -> float:
    t = t.astimezone(dt.timezone.utc)
    return t.timestamp() / 86400.0 + 2440587.5


def _kepler(M: float, e: float) -> float:
    E = M + e * math.sin(M) * (1 + e * math.cos(M))
    for _ in range(12):
        dE = (E - e * math.sin(E) - M) / (1 - e * math.cos(E))
        E -= dE
        if abs(dE) < 1e-9:
            break
    return E


def _sun(d: float) -> tuple[float, float, float, float]:
    """(ecliptic x, y of the Sun as seen from Earth, longitude deg, mean anomaly deg)"""
    w = 282.9404 + 4.70935e-5 * d
    e = 0.016709 - 1.151e-9 * d
    M = (356.0470 + 0.9856002585 * d) % 360
    E = _kepler(R(M), e)
    xv, yv = math.cos(E) - e, math.sqrt(1 - e * e) * math.sin(E)
    v, r = math.atan2(yv, xv), math.hypot(xv, yv)
    lon = v + R(w)
    return r * math.cos(lon), r * math.sin(lon), D(lon) % 360, M


def _planet(name: str, d: float, sx: float, sy: float) -> tuple[float, float, float]:
    N0, dN, i0, di, w0, dw, a0, da, e0, de, M0, dM = _EL[name]
    N, i, w, a, e = R(N0 + dN * d), R(i0 + di * d), R(w0 + dw * d), a0 + da * d, e0 + de * d
    M = R((M0 + dM * d) % 360)
    E = _kepler(M, e)
    xv, yv = a * (math.cos(E) - e), a * math.sqrt(1 - e * e) * math.sin(E)
    v, r = math.atan2(yv, xv), math.hypot(xv, yv)
    xh = r * (math.cos(N) * math.cos(v + w) - math.sin(N) * math.sin(v + w) * math.cos(i))
    yh = r * (math.sin(N) * math.cos(v + w) + math.cos(N) * math.sin(v + w) * math.cos(i))
    zh = r * math.sin(v + w) * math.sin(i)
    return xh + sx, yh + sy, zh


def _moon(d: float, sun_lon: float, sun_M: float) -> tuple[float, float, float]:
    """geocentric ecliptic (lon deg, lat deg, distance in Earth radii), with the main perturbations"""
    N, i = R(125.1228 - 0.0529538083 * d), R(5.1454)
    w, a, e = R(318.0634 + 0.1643573223 * d), 60.2666, 0.0549
    Mm = R((115.3654 + 13.0649929509 * d) % 360)
    E = _kepler(Mm, e)
    xv, yv = a * (math.cos(E) - e), a * math.sqrt(1 - e * e) * math.sin(E)
    v, r = math.atan2(yv, xv), math.hypot(xv, yv)
    xh = r * (math.cos(N) * math.cos(v + w) - math.sin(N) * math.sin(v + w) * math.cos(i))
    yh = r * (math.sin(N) * math.cos(v + w) + math.cos(N) * math.sin(v + w) * math.cos(i))
    zh = r * math.sin(v + w) * math.sin(i)
    lon, lat = D(math.atan2(yh, xh)), D(math.atan2(zh, math.hypot(xh, yh)))
    Ms = R(sun_M)
    Lm, Ls = D(N + w + Mm), sun_lon
    Dd, F = R(Lm - Ls), R(Lm - D(N))
    lon += (-1.274 * math.sin(Mm - 2 * Dd) + 0.658 * math.sin(2 * Dd) - 0.186 * math.sin(Ms) - 0.059 * math.sin(2 * Mm - 2 * Dd)
            - 0.057 * math.sin(Mm - 2 * Dd + Ms) + 0.053 * math.sin(Mm + 2 * Dd) + 0.046 * math.sin(2 * Dd - Ms) + 0.041 * math.sin(Mm - Ms)
            - 0.035 * math.sin(Dd) - 0.031 * math.sin(Mm + Ms) - 0.015 * math.sin(2 * F - 2 * Dd) + 0.011 * math.sin(Mm - 4 * Dd))
    lat += (-0.173 * math.sin(F - 2 * Dd) - 0.055 * math.sin(Mm - F - 2 * Dd) - 0.046 * math.sin(Mm + F - 2 * Dd)
            + 0.033 * math.sin(F + 2 * Dd) + 0.017 * math.sin(2 * Mm + F))
    return lon % 360, lat, r - 0.58 * math.cos(Mm - 2 * Dd) - 0.46 * math.cos(2 * Dd)


def _altaz(lon_deg: float, lat_deg: float, d: float, jd: float, moon_er: float | None = None) -> tuple[float, float]:
    """ecliptic lon/lat -> (altitude, azimuth) in degrees for HOME; azimuth 0 = north, 90 = east"""
    ecl = R(23.4393 - 3.563e-7 * d)
    lo, la = R(lon_deg), R(lat_deg)
    x, y, z = math.cos(lo) * math.cos(la), math.sin(lo) * math.cos(la) * math.cos(ecl) - math.sin(la) * math.sin(ecl), \
        math.sin(lo) * math.cos(la) * math.sin(ecl) + math.sin(la) * math.cos(ecl)
    ra, dec = math.atan2(y, x), math.asin(max(-1, min(1, z)))
    lst = R((280.46061837 + 360.98564736629 * (jd - 2451545.0) + HOME["lon"]) % 360)
    ha, phi = lst - ra, R(HOME["lat"])
    sin_alt = math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(ha)
    alt = math.asin(max(-1, min(1, sin_alt)))
    az = math.atan2(-math.cos(dec) * math.sin(ha), math.sin(dec) * math.cos(phi) - math.cos(dec) * math.sin(phi) * math.cos(ha))
    alt_d = D(alt)
    if moon_er:
        alt_d -= D(math.asin(1 / moon_er)) * math.cos(alt)      # the Moon is near enough that where you stand matters (~1 degree)
    return alt_d, D(az) % 360


def _positions(t: dt.datetime) -> dict:
    jd = _jd(t)
    d = jd - 2451543.5
    sx, sy, sun_lon, sun_M = _sun(d)
    out = {"Sun": _altaz(sun_lon, 0.0, d, jd)}
    ml, mb, mr = _moon(d, sun_lon, sun_M)
    out["Moon"] = _altaz(ml, mb, d, jd, mr)
    for name in _EL:
        x, y, z = _planet(name, d, sx, sy)
        out[name] = _altaz(D(math.atan2(y, x)) % 360, D(math.atan2(z, math.hypot(x, y))), d, jd)
    elong = (ml - sun_lon) % 360
    return {"pos": out, "elong": elong}


def compass(az: float) -> str:
    return ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"][int((az % 360) / 22.5 + 0.5) % 16]


def phase_name(elong: float) -> tuple[str, int]:
    lit = round((1 - math.cos(R(elong))) / 2 * 100)
    for limit, name in ((22.5, "New Moon"), (67.5, "Waxing crescent"), (112.5, "First quarter"), (157.5, "Waxing gibbous"), (202.5, "Full Moon"),
                        (247.5, "Waning gibbous"), (292.5, "Last quarter"), (337.5, "Waning crescent")):
        if elong < limit:
            return name, lit
    return "New Moon", lit


def _fmt(t: dt.datetime) -> str:
    return t.astimezone(TZ).strftime("%-I:%M %p")


def _passes(name: str, start: dt.datetime, hours: int = 24) -> dict:
    """rise / set / highest time of one object over the next `hours` (checked every 10 minutes)"""
    rise = sett = best = None
    best_alt, prev = -90.0, None
    for k in range(hours * 6 + 1):
        t = start + dt.timedelta(minutes=10 * k)
        alt = _positions(t)["pos"][name][0]
        if prev is not None:
            if prev < 0 <= alt and rise is None:
                rise = t
            if prev >= 0 > alt and sett is None:
                sett = t
        if alt > best_alt:
            best_alt, best = alt, t
        prev = alt
    return {"rise": _fmt(rise) if rise else None, "set": _fmt(sett) if sett else None, "highest": _fmt(best), "highest_alt": round(best_alt)}


def dawn_time(now: dt.datetime) -> dt.datetime:
    """When the morning sky is worth looking at: the sun 12 degrees below the horizon and rising (nautical twilight), next one after `now`."""
    t = now.replace(second=0, microsecond=0)
    prev = _positions(t)["pos"]["Sun"][0]
    for k in range(1, 24 * 12 + 1):
        t2 = t + dt.timedelta(minutes=5 * k)
        alt = _positions(t2)["pos"]["Sun"][0]
        if prev < -12 <= alt:
            return t2
        prev = alt
    return t + dt.timedelta(hours=12)


def sky_now(now: dt.datetime | None = None, view: str = "auto") -> dict:
    """Everything the sky page needs. view: "auto" (now; this evening if it is daytime), "evening" (8 PM tonight) or "dawn" (before sunrise)."""
    now = (now or dt.datetime.now(TZ)).astimezone(TZ)
    cur = _positions(now)
    state = "daylight" if cur["pos"]["Sun"][0] > -0.8 else "twilight" if cur["pos"]["Sun"][0] > -18 else "dark"
    if view == "dawn":
        look, label = dawn_time(now), "before sunrise"
    elif view == "evening":
        look, label = now.replace(hour=20, minute=0, second=0, microsecond=0), "8 PM tonight"
        if look < now - dt.timedelta(hours=4):
            look += dt.timedelta(days=1)
    elif state == "daylight":
        look, label = now.replace(hour=20, minute=0, second=0, microsecond=0), "8 PM tonight"
        if look < now:
            look = now
    else:
        look, label = now, "now"
    cur_look = _positions(look)
    st = cur_look["pos"]["Sun"][0]
    look_state = "daylight" if st > -0.8 else "twilight" if st > -18 else "dark"
    phase, lit = phase_name(cur_look["elong"])
    objs = []
    base = now.replace(minute=0, second=0, microsecond=0)
    for name in ("Sun", "Moon", "Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune"):
        alt, az = cur_look["pos"][name]
        p = _passes(name, base)
        objs.append({"name": name, "alt": round(alt, 1), "az": round(az, 1), "dir": compass(az), "up": alt > 0,
                     "naked_eye": name in NAKED_EYE, "rise": p["rise"], "set": p["set"], "highest": p["highest"], "highest_alt": p["highest_alt"],
                     "fact": FACT[name], "url": NASA[name]})
    return {"place": HOME["name"], "when": look.strftime("%A, %B %-d, %-I:%M %p"), "now": now.strftime("%-I:%M %p"), "state": look_state, "looking_at": label,
            "view": view, "moon": {"phase": phase, "lit": lit}, "objects": objs, "summary": summary(objs, phase, lit, look_state, label)}


def summary(objs: list[dict], phase: str, lit: int, state: str, label: str) -> str:
    """One plain paragraph Echo can say and the page can show."""
    when = "right now" if label == "now" else label
    up = [o for o in objs if o["up"] and o["name"] != "Sun" and o["naked_eye"]]
    bits = []
    for o in sorted(up, key=lambda o: -o["alt"]):
        if o["name"] == "Moon":
            bits.append(f"the Moon ({phase.lower()}, {lit}% lit) {o['alt']:.0f} degrees up in the {o['dir']}")
        else:
            bits.append(f"{o['name']} {o['alt']:.0f} degrees up in the {o['dir']}")
    if state == "daylight":
        return f"The Sun is up {when}, so the sky is too bright to see planets. " + ("Up in the daytime sky: " + "; ".join(bits) + "." if bits else "")
    return (f"{when.capitalize()} over {HOME['name']}: " + ("; ".join(bits) if bits else "no bright planets are above the horizon") + ".")


def note_for_model(s: dict | None = None) -> str:
    """The sky as computed here, for Echo's answer (so the numbers come from the chart, not from the model's memory): the sky now or this
    evening, and before sunrise tomorrow (the early-morning planets)."""
    s = s or sky_now()
    try:
        m = sky_now(view="dawn")
    except Exception:  # noqa: BLE001
        m = None
    seen = lambda x: "; ".join(f"{o['name']} {'up' if o['up'] else 'below horizon'} (alt {o['alt']:.0f}, {o['dir']}"
                               + (f", sets {o['set']}" if o["up"] and o["set"] else f", rises {o['rise']}" if o["rise"] else "") + ")"
                               for o in x["objects"] if o["naked_eye"] and o["name"] != "Sun") if (x := x) else ""
    lines = [f"[Computed sky chart for {s['place']}, {s['when']} ({s['state']}). {s['summary']} Moon: {s['moon']['phase']}, {s['moon']['lit']}% lit.",
             "Objects at that time: " + seen(s) + ".",
             (f"Early morning ({m['when']}, before sunrise): {m['summary']}" if m else ""),
             "A sky chart with a horizon, compass and these objects is open beside you (buttons switch between now, evening and before sunrise); "
             "say so briefly. Lead with this summary and the NASA events, never local town events, and do not ask whether he wants skywatching events: he already asked.]"]
    return "\n".join(x for x in lines if x)
