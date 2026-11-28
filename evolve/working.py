"""Working-memory snapshot: ONE labelled, read-only view over the five stores that together are Echo's working memory (see
docs/evolve/STAGE2_WORKING_MEMORY_REVIEW.md). Ids, counts and short labels only; no message text, nothing stored, nothing written back.
Never raises: a store that can't be read is reported as unavailable."""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import paths, ro

FRESH = {"offer": 180, "which_one": 180, "opened": 3600, "last_turn": 7 * 86400}


def _state(root: Path) -> dict:
    for name in ("state.json", "state.prev.json"):
        try:
            d = json.loads((root / "data" / name).read_text())
            if isinstance(d, dict):
                return d
        except (OSError, ValueError):
            continue
    return {}


def snapshot(root: Path | None = None, now: float | None = None) -> dict:
    root, now = Path(root or paths.ROOT), now or time.time()
    out: dict = {"generated": round(now), "parts": {}}
    st = _state(root)
    out["parts"]["state"] = {"available": bool(st), "age_s": round(now - st["saved_at"]) if st.get("saved_at") else None}
    ft = st.get("focus") or {}
    out["focus"] = {"memory_ids": list(ft.get("memory_ids") or [])[:12], "entities": list(ft.get("entities") or [])[:12]}
    out["fresh"] = {k: bool(isinstance(st.get(k), dict) and now - st[k].get("at", 0) <= s) for k, s in FRESH.items()}
    dl = st.get("dialogue") or {}
    threads = dl.get("threads") or []
    qs = [q for q in (dl.get("questions") or []) if isinstance(q, dict) and q.get("state") == "open"]
    out["conversation"] = {"turn": dl.get("turn"), "session": dl.get("session_id"), "mode": dl.get("mode"), "speaker": (dl.get("speaker") or {}).get("name"),
                           "threads": {s: sum(1 for t in threads if t.get("state") == s) for s in ("active", "suspended", "completed", "abandoned", "evicted")},
                           "active_thread": next((t.get("label") for t in reversed(threads) if t.get("state") == "active"), None)}
    out["unresolved_questions"] = {"open": len(qs), "at_cap": len(dl.get("questions") or []) >= 20, "by": sorted({q.get("asked_by", "?") for q in qs})}
    out["parts"]["dialogue"] = {"available": bool(dl), "caps_full": len(threads) >= 20 or len(dl.get("questions") or []) >= 20}
    try:
        db = ro.open_ro(root / "data" / "memory.sqlite")
        g = lambda k: int(db.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()[0] if db.execute("SELECT 1 FROM meta WHERE key=?", (k,)).fetchone() else 0)  # noqa: E731
        wf, su = g("window_from"), g("summarized_upto")
        n = db.execute("SELECT COUNT(*) FROM turns WHERE id>=? AND id>?", (wf, g("view_from"))).fetchone()[0]
        out["window"] = {"turns_in_view": n, "max_turns": 24, "keeps_after_reset": 8, "notes_total": db.execute("SELECT COUNT(*) FROM memories WHERE kind='summary'").fetchone()[0],
                         "turns_awaiting_note": db.execute("SELECT COUNT(*) FROM turns WHERE id>? AND id<?", (su, wf)).fetchone()[0]}
        out["parts"]["memory_db"] = {"available": True}
        db.close()
    except Exception as e:  # noqa: BLE001
        out["window"] = None
        out["parts"]["memory_db"] = {"available": False, "why": type(e).__name__}
    try:
        gdb = ro.open_ro(root / "data" / "goals.sqlite")
        t = [r[0] for r in gdb.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        out["objectives"] = {"open": gdb.execute("SELECT COUNT(*) FROM goals WHERE status='open'").fetchone()[0] if "goals" in t else 0}
        gdb.close()
    except Exception as e:  # noqa: BLE001
        out["objectives"] = None
        out["parts"]["goals"] = {"available": False, "why": type(e).__name__}
    out["reasoning_context"] = {"stored": False, "why": "the model runs with thinking off; there is no reasoning scratch to keep"}
    return out
