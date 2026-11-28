"""Echo's morning report (the owner, 2026-11-19): ONE short text to the owner around 7 AM saying how the night went at the house.

  what the night sweeps found (people, pests such as raccoons, vehicles), any alerts, who the camera recognised, how many visits are waiting for a name, and whether the camera side stayed healthy
  (the freeze watchdog restarting something, or fewer sweeps than a full night should have).

The window is yesterday 17:00 until now. Sent once a day, between 07:00 and 11:00 (a late start of the Mac still gets it; after 11:00 it is skipped rather than arriving as stale news). It goes through the same door as the
other alert texts (echolink/notify.py, kind "morning_report", the owner's number only), plain text, 300 characters at most. Nothing about the loved one, no names but the family's first names, no pictures. Standard library only.
"""
from __future__ import annotations

import collections
import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEND_FROM, SEND_UNTIL = 7, 11
MAX_CHARS = 300
SWEEP_EVERY_S = 3300


def _jl(p: Path) -> list[dict]:
    try:
        return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def _ts(s: str) -> float | None:
    try:
        return time.mktime(time.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None


def window_start(now: float) -> float:
    t = time.localtime(now - 86400)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 17, 0, 0, 0, 0, -1))


def gather(root: Path = ROOT, now: float | None = None) -> dict:
    now = now or time.time()
    lo = window_start(now)
    W = root / "data" / "watch"
    dirs = [W] + [d for d in sorted((root / "data").glob("watch-*")) if d.is_dir() and (W / f"hb-sweep-{d.name[len('watch-'):]}.json").exists()]      # the front camera + every other camera that has its own night sweep
    sweeps = [r for D in dirs for r in _jl(D / "sweeps.jsonl") if (_ts(r.get("at", "")) or 0) >= lo]
    pests = collections.Counter(p.get("kind", "animal") for r in sweeps for p in r.get("pests", []))
    alerts = [r for D in dirs for r in _jl(D / "alerts.jsonl") if (_ts(r.get("at", "")) or 0) >= lo]
    alert_titles = collections.Counter(str(r.get("title") or r.get("kind") or "alert") for r in alerts)
    named, waiting = collections.Counter(), 0
    try:
        c = sqlite3.connect(root / "data" / "faces" / "faces.sqlite", timeout=5)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(lo))
        for (n,) in c.execute("""SELECT p.name FROM subjects s JOIN people p ON p.id=s.person WHERE s.kind='person' AND s.status IN ('auto','named') AND s.at>=? AND p.name IN ('the owner','the loved one','Jamie') GROUP BY s.track""", (stamp,)):
            named[n] += 1
        waiting = c.execute("SELECT COUNT(DISTINCT track) FROM subjects WHERE status IN ('unknown','auto')").fetchone()[0]
        c.close()
    except sqlite3.Error:
        pass
    restarts = []
    try:
        for svc, v in json.loads((W / "watchdog.json").read_text()).items():
            if isinstance(v, dict) and float(v.get("last_restart", 0)) >= lo:
                restarts.append(svc)
    except (OSError, ValueError):
        pass
    expected = max(0, int((min(now, window_start(now) + 14 * 3600) - (window_start(now) + 1800)) / SWEEP_EVERY_S)) * len(dirs)   # a full night from about 17:30, for each camera that sweeps
    return {"sweeps": len(sweeps), "expected": expected, "people": sum(r.get("people", 0) for r in sweeps), "vehicles": sum(r.get("vehicles", 0) or 0 for r in sweeps),
            "pests": dict(pests), "alerts": dict(alert_titles), "named": dict(named), "waiting": waiting, "restarts": restarts}


def text(d: dict) -> str:
    """The message: facts first, only what is worth saying, never more than MAX_CHARS."""
    parts = []
    if d["sweeps"]:
        found = []
        found.append(f"{d['people']} {'person' if d['people'] == 1 else 'people'} seen" if d["people"] else "nobody near the house")
        found.append(("possible " + " and ".join(sorted(d["pests"]))) if d["pests"] else "no raccoons")
        if d["vehicles"]:
            found.append(f"{d['vehicles']} vehicle sighting{'s' if d['vehicles'] != 1 else ''}")
        parts.append(f"{d['sweeps']} sweeps overnight: " + ", ".join(found) + ".")
    else:
        parts.append("No night sweeps were logged.")
    if d["named"]:
        parts.append("Recognised: " + ", ".join(sorted(d["named"])) + ".")
    unfamiliar = {k: v for k, v in d["alerts"].items() if "back door" in k.lower() or "unfamiliar" in k.lower() or "someone" in k.lower()}
    if unfamiliar:
        parts.append(f"{sum(unfamiliar.values())} unfamiliar-person alert{'s' if sum(unfamiliar.values()) != 1 else ''}.")
    if d["waiting"]:
        parts.append(f"{d['waiting']} visits wait for a name (Home, Who?).")
    health = []
    if d["restarts"]:
        health.append("restarted " + ", ".join(sorted(d["restarts"])))
    if d["expected"] >= 4 and d["sweeps"] < 0.7 * d["expected"]:
        health.append(f"only {d['sweeps']} of about {d['expected']} sweeps ran")
    parts.append("Camera: " + ("; ".join(health) + "." if health else "healthy all night."))
    msg = "Good morning. " + " ".join(parts)
    return msg if len(msg) <= MAX_CHARS else msg[: MAX_CHARS - 1].rsplit(" ", 1)[0] + "…"


def send_if_due(root: Path = ROOT, now: float | None = None, send=None) -> str:
    """Send today's report if it is between 07:00 and 11:00 and not sent yet. Returns what happened ('sent', 'not yet', 'too late', 'already sent', or the sender's own word)."""
    now = now or time.time()
    h = time.localtime(now).tm_hour
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    if h < SEND_FROM:
        return "not yet"
    if h >= SEND_UNTIL:
        return "too late"
    p = root / "data" / "watch" / "morning_state.json"
    try:
        if json.loads(p.read_text()).get("sent") == today:
            return "already sent"
    except (OSError, ValueError):
        pass
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".m-")
    with os.fdopen(fd, "w") as f:
        json.dump({"sent": today}, f)                                  # claimed first: a failure never turns into a second text
    os.replace(tmp, p)
    if send is None:
        from echolink import notify
        send = lambda m: notify.send("morning_report", m, root)  # noqa: E731
    r = send(text(gather(root, now)))
    return "sent" if r == "sent" else r
