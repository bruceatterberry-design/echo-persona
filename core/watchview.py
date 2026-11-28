"""A read-only snapshot of the carport camera for the Home plugin's screens (Cat Roll, Camera alerts, status).

Plugins run sandboxed and cannot read Echo's data folders, so the core reads data/watch/ here and hands the plugin this snapshot
(the same pattern as Echo Evolve's status). Only names of picture files go out, never picture bytes; the screens fetch a picture by
plain filename from /api/watch/image/<name> (image_path below refuses anything but a plain .jpg name inside data/watch/snaps or alerts).
Read-only: nothing here moves the camera or writes anything. Standard library only.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAFE = re.compile(r"^[A-Za-z0-9._-]{1,120}\.jpg$")
BUCKETS = ["morning", "midday", "afternoon", "evening", "night"]


def bucket(hour: int) -> str:
    return ("morning" if 5 <= hour < 11 else "midday" if 11 <= hour < 15 else "afternoon" if 15 <= hour < 17
            else "evening" if 17 <= hour < 22 else "night")        # evening starts at 5 so after-dark pictures in winter are not called "afternoon"


def _jsonl(path: Path, last: int = 600) -> list[dict]:
    try:
        lines = path.read_text().splitlines()[-last:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            r = json.loads(line)
            if isinstance(r, dict):
                out.append(r)
        except ValueError:
            continue
    return out


def roster(root: Path = ROOT) -> list[dict]:
    try:
        d = json.loads((root / "config" / "cats.json").read_text())
    except (OSError, ValueError):
        return []
    return [c for c in d.get("cats", []) if isinstance(c, dict) and c.get("name")]


def identify(color: str, cats: list[dict]) -> str:
    """The cat's name if the model's colour words fit exactly ONE cat on the owner's list; otherwise '' (a cat, name not sure)."""
    c = " ".join(str(color or "").lower().replace("/", " and ").split())
    hits = [x["name"] for x in cats if any(k in c for k in (x.get("keywords") or []))]
    return hits[0] if len(hits) == 1 else ""


def _ts(s: str) -> float | None:
    try:
        return time.mktime(time.strptime(s, "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


def _sfx(cam: str) -> str:
    """"" for the front camera, "-patio" for a camera named patio (the same naming as echolink/camera_paths.py; a bad name raises, it never falls back to the front camera)."""
    cam = (cam or "").strip().lower()
    if cam and not re.fullmatch(r"[a-z0-9]{1,12}", cam):
        raise ValueError("not a camera name")
    return f"-{cam}" if cam else ""


def cameras(root: Path = ROOT) -> list[dict]:
    """Every camera Echo has: the front one first, then each config/watch-<name>.json (only cameras whose service data folder exists)."""
    out = [{"id": "", "label": "Front"}]
    for f in sorted((root / "config").glob("watch-*.json")):
        name = f.stem[len("watch-"):]
        if re.fullmatch(r"[a-z0-9]{1,12}", name) and (root / "data" / f"watch-{name}").is_dir():
            out.append({"id": name, "label": name.capitalize()})
    return out


def image_path(name: str, root: Path = ROOT, cam: str = "") -> Path | None:
    if not SAFE.match(name or ""):
        return None
    base = root / "data" / f"watch{_sfx(cam)}"
    if name == "live.jpg":                       # the camera service's latest frame ("what it sees right now")
        p = base / "live.jpg"
        return p if p.is_file() else None
    for folder in ("snaps", "alerts"):
        p = base / folder / name
        if p.is_file():
            return p
    if not cam:                                  # no camera named (a plain picture link): look in the other cameras' folders too, the file names are time-stamped
        for c in cameras(root)[1:]:
            for folder in ("snaps", "alerts"):
                p = root / "data" / f"watch-{c['id']}" / folder / name
                if p.is_file():
                    return p
    if name.startswith(("cam-", "pet-")):                      # a small crop of one subject (core/identity.py's "Who?" cards): same plain-name rule
        p = root / "data" / "faces" / "crops" / name
        if p.is_file():
            return p
    return None


def _who(root: Path) -> dict:
    """The "Who?" screen: unknown subjects waiting for a name (core/identity.py). Crops only; a failure here never breaks the camera screens."""
    try:
        from core import identity
        return {"cards": identity.pending(12, root), "names": identity.names(root), **identity.counts(root)}
    except Exception:  # noqa: BLE001
        return {"cards": [], "names": [], "waiting": 0, "named": 0}


def snapshot(root: Path = ROOT, now: float | None = None, days: int = 14, roll_size: int = 48, cam: str = "") -> dict:
    now = now or time.time()
    watch = root / "data" / f"watch{_sfx(cam)}"
    cats = roster(root)
    try:
        status = json.loads((watch / "status.json").read_text())
    except (OSError, ValueError):
        status = {}

    sightings, groups = [], {}
    for r in _jsonl(watch / "animals.jsonl"):
        at = _ts(r.get("at", ""))
        if at is None or now - at > days * 86400 or not isinstance(r.get("snap"), str) or not SAFE.match(r["snap"]) or not image_path(r["snap"], root, cam):
            continue                                       # a deleted picture is gone from the roll AND from "seen today"
        name = identify(r.get("color", ""), cats) if r.get("kind") == "cat" else ""
        s = {"at": r["at"], "view": r.get("view", ""), "kind": r.get("kind", ""), "name": name, "color": str(r.get("color", ""))[:30],
             "conf": float(r.get("conf") or 0), "people": int(r.get("people") or 0), "snap": r["snap"]}
        sightings.append(s)
        # the Cat Roll: only cats, nobody else in the frame, a confident look, and the picture must still exist
        if s["kind"] == "cat" and s["people"] == 0 and s["conf"] >= 0.6 and image_path(s["snap"], root, cam):
            hour = int(r["at"][11:13])
            key = (r["at"][:10], bucket(hour), name or "cat")
            score = s["conf"] * min(float(r.get("sharp") or 0), 3000.0) / 3000.0
            if key not in groups or score > groups[key][0]:
                groups[key] = (score, {**s, "bucket": bucket(hour), "score": round(score, 3)})
    roll = [g[1] for g in sorted(groups.values(), key=lambda g: g[1]["at"], reverse=True)][:roll_size]

    alerts = []
    for r in reversed(_jsonl(watch / "alerts.jsonl", 200)):
        at = _ts(r.get("at", ""))
        if at is None or not r.get("title") or now - at > 3 * 86400:
            continue
        alerts.append({"at": r["at"], "kind": r.get("kind", ""), "title": str(r["title"])[:80], "text": str(r.get("text", ""))[:200],
                       "loud": bool(r.get("loud")), "images": [n for n in (r.get("images") or []) if isinstance(n, str) and SAFE.match(n)][:3]})
        if len(alerts) >= 30:
            break

    today = time.strftime("%Y-%m-%d", time.localtime(now))
    seen_today = sorted({s["name"] or "a cat" for s in sightings if s["at"][:10] == today and s["kind"] == "cat"})
    try:
        live_age = round(now - (watch / "live.jpg").stat().st_mtime)
    except OSError:
        live_age = None
    try:
        saved = json.loads((root / "config" / f"watch_views{_sfx(cam)}.json").read_text()).get("views") or {}
    except (OSError, ValueError):
        saved = {}
    return {"cam": cam, "cameras": cameras(root), "status": {k: status.get(k) for k in ("view", "phase", "at", "dark", "hold")}, "live_age": live_age,
            "views": [{"id": k, "label": str(v.get("label", k))[:30]} for k, v in saved.items() if isinstance(v, dict)], "cats": [{"name": c["name"], "look": str(c.get("look", ""))[:100]} for c in cats],
            "roll": roll, "alerts": alerts, "seen_today": seen_today, "buckets": BUCKETS, "who": _who(root),
            "counts": {"sightings": len(sightings), "roll": len(roll), "alerts": len(alerts)}}


def state(root: Path = ROOT, now: float | None = None, cam: str = "") -> dict:
    """What the camera screen in the Android app needs, cheaply: the saved views, where the camera is looking and whether somebody is steering it."""
    now = now or time.time()
    watch = root / "data" / f"watch{_sfx(cam)}"
    try:
        status = json.loads((watch / "status.json").read_text())
    except (OSError, ValueError):
        status = {}
    try:
        live_age = round(now - (watch / "live.jpg").stat().st_mtime)
    except OSError:
        live_age = None
    try:
        saved = json.loads((root / "config" / f"watch_views{_sfx(cam)}.json").read_text()).get("views") or {}
    except (OSError, ValueError):
        saved = {}
    return {"cam": cam, "cameras": cameras(root), "status": {k: status.get(k) for k in ("view", "phase", "at", "dark", "hold", "light", "sos")}, "live_age": live_age,
            "views": [{"id": k, "label": str(v.get("label", k))[:30]} for k, v in saved.items() if isinstance(v, dict)]}
