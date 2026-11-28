"""Camera alerts for the tablets (feature "camera"): a quiet list the tablet pulls, like Notifications, but with pictures.

The camera service (scripts/watch_service.py) writes data/watch/alerts.jsonl; this module only READS it and serves the pictures it names.
Silent by default: an alert is "loud" only when the service marked it so (someone at the back door after dark, or a package), and even then the
tablet decides what a loud one does. Nothing here sends anything anywhere; pictures only go to a signed-in device that has the feature.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

WATCH = Path(__file__).resolve().parents[1] / "data" / "watch"
SAFE = re.compile(r"^[A-Za-z0-9._-]{1,120}\.jpg$")
KEEP_SECONDS = 3 * 86400


def watch_dir(cam: str = "") -> Path:
    """The folder of one camera's files ("" = the front camera). A bad name raises HTTP 400 instead of falling back to the front camera."""
    cam = (cam or "").strip().lower()
    if cam and not re.fullmatch(r"[a-z0-9]{1,12}", cam):
        from fastapi import HTTPException
        raise HTTPException(400, "Bad camera.")
    return WATCH.parent / (f"watch-{cam}" if cam else "watch")


def _clip(s: str, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _cleared_file(user: str, watch: Path) -> Path:
    return watch / f"cleared-{re.sub(r'[^a-z0-9]', '', user.lower())[:20] or 'x'}.json"


def cleared_ids(user: str, watch: Path = WATCH) -> set[str]:
    try:
        return set(json.loads(_cleared_file(user, watch).read_text()))
    except (OSError, ValueError):
        return set()


def alerts(user: str, watch: Path = WATCH, cleared: set[str] | None = None, limit: int = 30, now: float | None = None, cam: str = "") -> dict:
    """Newest first. Entries without a title (internal 'delivery checked, nothing new' lines) are not shown."""
    now = now or time.time()
    items: list[dict] = []
    try:
        lines = (watch / "alerts.jsonl").read_text().splitlines()
    except OSError:
        lines = []
    for line in reversed(lines):
        try:
            r = json.loads(line)
            at = time.mktime(time.strptime(r["at"], "%Y-%m-%dT%H:%M:%S"))
        except (ValueError, KeyError, TypeError):
            continue
        if not r.get("title") or now - at > KEEP_SECONDS:
            continue
        i = f"cam{'-' + cam if cam else ''}:{r['at']}:{r.get('kind', '')}"
        if i in (cleared or set()):
            continue
        imgs = [n for n in (r.get("images") or []) if isinstance(n, str) and SAFE.match(n)]
        items.append({"id": i, "at": r["at"], "kind": r.get("kind", ""), "title": _clip(r["title"], 80), "detail": _clip(r.get("text", ""), 200),
                      "loud": bool(r.get("loud")), "images": [f"/v1/camera/image/{n}" + (f"?cam={cam}" if cam else "") for n in imgs], "to": "Camera"})
        if len(items) >= limit:
            break
    return {"count": len(items), "items": items, "at": now}


def clear_all(user: str, ids: list[str], watch: Path = WATCH) -> int:
    f = _cleared_file(user, watch)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(sorted(set(ids) | cleared_ids(user, watch))[-500:]))
    return len(ids)


def image_path(name: str, watch: Path = WATCH) -> Path | None:
    """The picture for a filename the alert list handed out. Plain names only: no folders, no '..', only .jpg."""
    if not SAFE.match(name or ""):
        return None
    for folder in ("alerts", "snaps"):
        p = watch / folder / name
        if p.is_file():
            return p
    return None
