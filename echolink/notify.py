"""Important Echo alerts as a text to OWNER only (his standing OK, 2026-11-16; the loved one does not want texts; no outside push service).

One door for everything that wants to text him, so the limits are shared: a daily cap and no repeat of the same kind within a window.
Settings (private, gitignored, chmod 600): config/alerts.json
    {"text_owner_to": "<number>", "enabled": ["camera_package", ...], "per_day": 8, "repeat_minutes": 20}
A kind that is not in "enabled" is never texted (it can still show on the tablet). No number = texting is off.
Texts go through Echo's own path (Messages via the owner's iPhone, logged in data/calls/owner/outbox.jsonl). Plain text only: no pictures,
no names of anyone but the owner. Standard library only, so the camera service and the Echo core can both import it.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENABLED = ["camera_package", "camera_door_night", "crisis_alert"]


def _cfg(root: Path) -> dict:
    try:
        d = json.loads((root / "config" / "alerts.json").read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _state_path(root: Path) -> Path:
    return root / "data" / "alerts" / "texts.json"


def _recent(root: Path, now: float) -> list[dict]:
    try:
        rows = json.loads(_state_path(root).read_text())
    except (OSError, ValueError):
        rows = []
    return [r for r in rows if isinstance(r, dict) and now - float(r.get("at", 0)) < 86400]


def _save(root: Path, rows: list[dict]) -> None:
    p = _state_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".t-")
    with os.fdopen(fd, "w") as f:
        json.dump(rows[-200:], f)
    os.replace(tmp, p)


def send(kind: str, message: str, root: Path = ROOT, phone=None, now: float | None = None, urgent: bool = False) -> str:
    """Returns 'sent', 'off' (no number), 'not enabled', 'limit', 'duplicate' or 'failed: <why>'. Never raises.
    `urgent` (only the camera SOS uses it) skips the daily cap and the no-repeat rule: a pressed SOS must always reach the owner. It still needs his number and the kind switched on."""
    try:
        if root == ROOT and phone is None and os.environ.get("PYTEST_CURRENT_TEST"):
            return "off"       # a test can never text the owner's real phone (it did, 2026-11-25: eight false crisis alerts)
        now = now or time.time()
        cfg = _cfg(root)
        number = str(cfg.get("text_owner_to") or "").strip()
        if not number:
            return "off"
        if kind not in (cfg.get("enabled") if isinstance(cfg.get("enabled"), list) else DEFAULT_ENABLED):
            return "not enabled"
        rows = _recent(root, now)
        counted = [r for r in rows if r.get("kind") != "morning_report"]      # 11-24: the 7 AM report is the owner's scheduled text; it must not use up the night's alert allowance
        if kind != "morning_report" and len(counted) >= int(cfg.get("per_day") or 8) and not urgent:
            return "limit"
        if not urgent and any(r.get("kind") == kind and now - float(r["at"]) < 60 * int(cfg.get("repeat_minutes") or 20) for r in rows):
            return "duplicate"
        if phone is None:
            from echolink.macphone import MacPhone
            phone = MacPhone(root / "data" / "calls")
        phone.text("owner", "the owner", number, " ".join(str(message).split())[:300])
        rows.append({"at": now, "kind": kind})
        _save(root, rows)
        return "sent"
    except Exception as e:  # noqa: BLE001
        return f"failed: {type(e).__name__}: {str(e)[:120]}"
