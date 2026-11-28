"""Which app features each person (and each device) gets. Decided on the Mac, never on the tablet.

the owner: "if she doesn't want a feature, I can tell you later and we can remove it only from her tablet but not mine."
So every menu entry and every school-portal tool has a key here. A feature is shown on a device when:
    it is on by default for that person (DEFAULTS below)
    and it is not switched off for the person (config "users") or for that one device (config "devices")
    plus anything switched ON for that one device (so one device can get something its person doesn't by default)
and a portal tool also needs the portal itself. The tablet asks `/v1/me` and builds its menu from the answer; an old app that
does not know about `features` simply shows what it always did. Nothing is deleted when a feature is switched off: the data stays.

Config file (config/echolink_features.json), written only through this module:
    {"users": {"loved_one": {"off": ["portal_progress"]}}, "devices": {"<device id>": {"off": [...], "on": [...]}}}
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

BOTH, OWNER, LOVED_ONE = ("owner", "loved_one"), ("owner",), ("loved_one",)
# key: (label, who has it by default, the feature it belongs to or None)
FEATURES: dict[str, tuple[str, tuple[str, ...], str | None]] = {
    "echo": ("Echo", BOTH, None),
    "world": ("Echo's World", BOTH, None),
    "notifications": ("Notifications", BOTH, None),
    "camera": ("Camera alerts", BOTH, None),
    "system": ("System", BOTH, None),
    "memories": ("Memories", OWNER, None),
    "discoveries": ("Discoveries", OWNER, None),
    "newtricks": ("NewTricks", OWNER, None),
    "show_echo": ("Show Echo", OWNER, None),
    "scanner": ("Scanner", OWNER, None),
    "calls": ("Calls", OWNER, None),
    "together": ("Talk together", OWNER, None),
    "portal": ("MSD Teacher Portal", LOVED_ONE, None),
    "portal_students": ("Students", LOVED_ONE, "portal"),
    "portal_collect": ("Collect: photos, voice notes, notes, measurements", LOVED_ONE, "portal"),
    "portal_journal": ("Audio notes journal", LOVED_ONE, "portal"),
    "portal_documents": ("Document center: IEPs, reports, parent letters", LOVED_ONE, "portal"),
    "portal_iep_help": ("IEP assistance", LOVED_ONE, "portal"),
    "portal_conference": ("Conference summaries", LOVED_ONE, "portal"),
    "portal_progress": ("Progress monitoring", LOVED_ONE, "portal"),
    "portal_schedules": ("Visual schedules", LOVED_ONE, "portal"),
    "portal_print": ("Printing", LOVED_ONE, "portal"),
}
ORDER = list(FEATURES)


class Features:
    def __init__(self, path: Path | str):
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _off(cfg: dict, scope: str, who: str, which: str) -> set[str]:
        v = (cfg.get(scope) or {}).get(who) or {}
        out = v.get(which) if isinstance(v, dict) else None
        return {k for k in (out or []) if isinstance(k, str)}

    def resolve(self, user: str, device_id: str = "") -> list[str]:
        """The features this person's device shows, in menu order."""
        cfg = self._load()
        on = {k for k, (_l, who, _p) in FEATURES.items() if user in who}
        on -= self._off(cfg, "users", user, "off")
        on |= self._off(cfg, "users", user, "on") & set(FEATURES)
        if device_id:
            on -= self._off(cfg, "devices", device_id, "off")
            on |= self._off(cfg, "devices", device_id, "on") & set(FEATURES)
        on = {k for k in on if FEATURES[k][2] is None or FEATURES[k][2] in on}      # a portal tool needs the portal
        return [k for k in ORDER if k in on]

    def set(self, scope: str, who: str, feature: str, state: str) -> dict:
        """scope 'user' or 'device'; state 'on' (back to the default / forced on for a device) or 'off'. Returns the new config entry."""
        if scope not in ("user", "device") or feature not in FEATURES or state not in ("on", "off") or not who:
            raise ValueError("unknown scope, feature or state")
        cfg = self._load()
        sect = cfg.setdefault("users" if scope == "user" else "devices", {})
        e = sect.setdefault(who, {})
        off, on = set(e.get("off") or []), set(e.get("on") or [])
        if state == "off":
            off.add(feature)
            on.discard(feature)
        elif scope == "user":        # for a person, "on" = back to their default; a feature that is not theirs by default is forced on
            off.discard(feature)
            if who in FEATURES[feature][1]:
                on.discard(feature)
            else:
                on.add(feature)
        else:                        # for one device, "on" forces it on (removing a device-level "off" first)
            if feature in off:
                off.discard(feature)
            else:
                on.add(feature)
        e["off"], e["on"] = sorted(off), sorted(on)
        if not e["off"] and not e["on"]:
            sect.pop(who, None)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".feat-")
        with os.fdopen(fd, "w") as f:
            json.dump(cfg, f, indent=1)
        os.replace(tmp, self.path)
        return sect.get(who, {})

    def describe(self) -> dict:
        cfg = self._load()
        return {"features": {k: {"label": v[0], "default_for": list(v[1]), "part_of": v[2]} for k, v in FEATURES.items()},
                "users": cfg.get("users", {}), "devices": cfg.get("devices", {})}
