"""EDIM health for the Mon/Wed/Fri check-in (Phase 5 monitoring): counts and timings only, no conversation words.

    .venv/bin/python scripts/edim_health.py [days=3] → prints JSON; the check-in saves it to data/checkins/edim-<date>.json
Reads data/workspace.sqlite (turn records) and GET /api/dialogue on the running core. Changes nothing.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    days = float(sys.argv[1]) if len(sys.argv) > 1 else 3
    out: dict = {"date": time.strftime("%Y-%m-%d %H:%M"), "days": days}
    try:
        with urllib.request.urlopen("http://127.0.0.1:8765/api/dialogue", timeout=3) as r:
            live = json.loads(r.read())
        out["live"] = {k: live.get(k) for k in ("edim", "awareness", "errors", "update_ms", "llm_calls")}
    except Exception as e:  # noqa: BLE001
        out["live"] = {"unreachable": type(e).__name__}
    actions, curiosity, ms, first_on, first_off = Counter(), Counter(), [], [], []
    turns = 0
    try:
        db = sqlite3.connect(f"file:{ROOT / 'data' / 'workspace.sqlite'}?mode=ro", uri=True)
        for rec_s, first in db.execute("SELECT record, first_ms FROM turns WHERE started > ?",
                                       (time.time() - days * 86400,)):
            rec = json.loads(rec_s)
            dl = rec.get("dialogue") or {}
            turns += 1
            if dl.get("edim") == "on":
                actions[(dl.get("plan") or {}).get("action", "none")] += 1
                if dl.get("curiosity"):
                    curiosity[dl["curiosity"]] += 1
                if isinstance(dl.get("ms"), (int, float)):
                    ms.append(dl["ms"])
                if first and rec.get("route", "").startswith("llm"):
                    first_on.append(first)
            elif first and rec.get("route", "").startswith("llm"):
                first_off.append(first)
    except Exception as e:  # noqa: BLE001
        out["records_error"] = type(e).__name__

    def med(xs):
        xs = sorted(xs)
        return xs[len(xs) // 2] if xs else None
    out.update(turns=turns, edim_turns=sum(actions.values()), actions=dict(actions), curiosity=dict(curiosity),
               edim_ms_median=med(ms), edim_ms_max=max(ms) if ms else None,
               first_word_ms_median={"edim_on": med(first_on), "edim_off": med(first_off)},
               notes_added=sum(v for k, v in actions.items() if k not in ("CONTINUE", "RESPOND", "CHANGE_TOPIC", "none")))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
