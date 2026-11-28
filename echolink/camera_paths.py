"""Which camera's files? One place that knows the naming (the owner, 2026-11-19: a second Tapo at the back of the house).

The FRONT camera is the original and keeps its names unchanged (cam = ""): data/watch/, config/watch.json, config/watch_views.json. A second camera called e.g. "back" gets the same names with "-back" added:
data/watch-back/, config/watch-back.json, config/watch_views-back.json. A camera name is 1-12 lowercase letters or digits; anything else is refused, so a typo can never fall back to the front camera's files.
Standard library only (the camera service, the core and the recognition worker all use it).
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = re.compile(r"^[a-z0-9]{1,12}$")
CONFIGS = ("watch.json", "watch_views.json", "watch_zones.json")


def clean(cam: str | None) -> str:
    cam = (cam or "").strip().lower()
    if cam and not NAME.match(cam):
        raise ValueError(f"not a camera name: {cam!r} (1-12 lowercase letters or digits)")
    return cam


def suffix(cam: str | None) -> str:
    c = clean(cam)
    return f"-{c}" if c else ""


def data_dir(root: Path = ROOT, cam: str | None = "") -> Path:
    return Path(root) / "data" / f"watch{suffix(cam)}"


def config_name(base: str, cam: str | None = "") -> str:
    """"watch.json" -> "watch-back.json" for the back camera, unchanged for the front camera. Only the camera's own three config files are renamed."""
    if base not in CONFIGS:
        return base
    stem, dot, ext = base.partition(".")
    return f"{stem}{suffix(cam)}{dot}{ext}"


def cameras(root: Path = ROOT) -> list[str]:
    """Every camera that has a data folder: [""] for the front plus any "-name" ones, e.g. ["", "back"]."""
    out = [""] if data_dir(root, "").is_dir() else []
    d = Path(root) / "data"
    return out + sorted(p.name[len("watch-"):] for p in d.glob("watch-*") if p.is_dir() and NAME.match(p.name[len("watch-"):]))
