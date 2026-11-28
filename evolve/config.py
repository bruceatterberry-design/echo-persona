"""Tunable settings with safe defaults. Unknown keys are ignored; bad values fall back to the default."""
from __future__ import annotations

import json
from . import paths

DEFAULTS = {
    "enabled": True,                 # engine on/off (status + queues only at Stage 1; nothing acts on its own yet)
    "quiet_hours": {"start": "22:00", "end": "07:00"},
    "research": {"max_per_day": 5, "max_minutes_per_task": 10, "allow_echo_initiated": False},   # allow_echo_initiated: may Echo start outside-AI discussions himself?
    "providers": {},                 # Stage 4: per-provider {enabled, daily_budget}; all off by default
    "tower": {"use": True},
    "share": {"enabled": True},     # may Echo bring up finished research in conversation (only through memory/curiosity.py's own limits)
    "peer": {"enabled": False, "peer": "peer", "per_hour": 6, "per_day": 20},     # inbound/outbound exchange with Peer (evolve/peer.py): OFF by default
    "dream_sync": {"enabled": True, "every_minutes": 30},     # the timer (evolve/timer.py); nothing is sent until the owner trusts the Tower
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if k in base:
            if isinstance(base[k], dict) and isinstance(v, dict):
                out[k] = _merge(base[k], v) if base[k] else dict(v)
            elif type(v) is type(base[k]):
                out[k] = v
    return out


def load() -> dict:
    try:
        raw = json.loads(paths.CONFIG.read_text())
    except (OSError, ValueError):
        raw = {}
    return _merge(DEFAULTS, raw if isinstance(raw, dict) else {})


def set_enabled(on: bool) -> dict:
    try:
        raw = json.loads(paths.CONFIG.read_text())
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    raw["enabled"] = bool(on)
    paths.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    paths.CONFIG.write_text(json.dumps(raw, indent=2))
    return load()
