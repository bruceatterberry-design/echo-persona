"""A read-only snapshot for the Morning Digest NewTricks plugin: today's weather and last night's security report.

Plugins run sandboxed and cannot read Echo's data folders or import his core (core/plugin_runner.py), so the core reads
the data here and hands the plugin this snapshot (the same pattern as core/watchview.py for Home, core/church.py for
Church & Bible Companion). Nothing new is fetched or computed: this calls the exact same code Echo's own replies use
for weather (core/noaa.py) and the exact text already composed for the owner's nightly report (echolink/morning.py).
Read-only: nothing here sends a text, touches a camera, or changes anything.
"""
from __future__ import annotations

import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def snapshot(root: Path = ROOT, now: float | None = None) -> dict:
    """{"weather": {...} | {"error": ...}, "night": {"summary": str} | {"error": ...}}"""
    now = now if now is not None else time.time()
    out: dict = {"at": now}
    try:
        from core import noaa
        w = noaa.get(with_alerts=False)
        out["weather"] = {"place": w.get("place"), "now": w.get("now"), "today": (w.get("days") or [{}])[0]}
    except Exception as e:  # noqa: BLE001  (NOAA can be down; the plugin says so plainly rather than failing)
        out["weather"] = {"error": type(e).__name__}
    try:
        from echolink import morning as night_report
        d = night_report.gather(root, now)
        out["night"] = {"summary": night_report.text(d)}
    except Exception as e:  # noqa: BLE001
        out["night"] = {"error": type(e).__name__}
    return out
