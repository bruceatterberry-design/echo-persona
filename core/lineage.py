"""Echo's lineage (Section 10, steps 1-2): an append-only tree of his own generations.

One record per training generation, kept AND discarded ("a discarded generation is still a generation"): what the adapter changed, whether the safety gate kept it, and why.
Plain data only: never prompts, weights or keys. One JSON object per line in state/lineage.jsonl; no new dependencies, no network. The generation number is derived from the log itself
(len(records) + 1), so it survives restarts. Nothing here changes the gate's keep/discard rule: `record` is called AFTER a decision and can never raise into the caller.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "state" / "lineage.jsonl"
TZ = ZoneInfo("America/Chicago")
FIELDS = ("adapter", "trained_on", "verdict", "why", "deltas", "scorecard")
VERDICTS = ("kept", "discarded")
STR_MAX = 300
SECRETISH = re.compile(r"(sk-[A-Za-z0-9_-]{10,}|api[_-]?key|bearer\s+[A-Za-z0-9._-]{12,}|-----BEGIN|[A-Za-z0-9+/]{40,}={0,2})", re.I)


def _p(path) -> Path:
    return Path(path) if path else PATH


def _clean(v, depth: int = 0):
    """Plain data only: strings are shortened and anything that looks like a key is replaced; unknown types become their short string form."""
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, str):
        return "[removed: looked like a secret]" if SECRETISH.search(v) else v[:STR_MAX]
    if depth >= 3:
        return None
    if isinstance(v, (list, tuple)):
        return [_clean(x, depth + 1) for x in list(v)[:30]]
    if isinstance(v, dict):
        return {str(k)[:40]: _clean(x, depth + 1) for k, x in list(v.items())[:30]}
    return str(v)[:STR_MAX]


def _read(path=None) -> list[dict]:
    out = []
    try:
        with open(_p(path)) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue                      # a torn line never hides the rest of the tree
                if isinstance(r, dict):
                    out.append(r)
    except OSError:
        pass
    return out


def _generations(path=None) -> list[dict]:
    return [r for r in _read(path) if r.get("event", "generation") == "generation"]


def generation(path=None) -> int:
    """The current generation number: the next one to be recorded."""
    return len(_generations(path)) + 1


def record(path=None, **fields) -> dict:
    """Append one generation and return it. Only the known fields are kept (adapter name, not a path or weights); `verdict` must be kept or discarded."""
    if fields.get("verdict") not in VERDICTS:
        raise ValueError("verdict must be 'kept' or 'discarded'")
    p = _p(path)
    rec = {"generation": generation(p), "at": datetime.now(TZ).isoformat(timespec="seconds")}
    for k in FIELDS:
        v = fields.get(k)
        if k == "adapter" and isinstance(v, str):
            v = Path(v).name                       # a name, never a directory layout
        rec[k] = _clean(v)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as f:
        f.write(json.dumps(rec) + "\n")
    return rec


def tree(n: int = 10, path=None) -> list[dict]:
    """The last n generations, newest last."""
    g = _generations(path)
    return g[-n:] if n > 0 else []


def _first_delta(rec: dict) -> float | None:
    d = (rec.get("deltas") or {}).get("reasoning")
    try:
        return round(float(d["new"]) - float(d["old"]), 4)
    except (TypeError, KeyError, ValueError):
        return None


def stats(path=None) -> dict:
    g = _generations(path)
    kept = sum(1 for r in g if r.get("verdict") == "kept")
    ds = [d for d in (_first_delta(r) for r in g) if d is not None]
    return {"generations": len(g), "kept": kept, "discarded": len(g) - kept,
            "survival_rate": round(kept / len(g), 3) if g else None, "best_reasoning_delta": max(ds) if ds else None}


def summary_line(path=None) -> str:
    """One line for Awareness: current generation, last verdict, survival rate. Honest when there is no history yet."""
    g, s = _generations(path), stats(path)
    if not g:
        return f"Lineage: generation {generation(path)} is the first; no training run has been judged yet."
    last = g[-1]
    return f"Lineage: generation {generation(path)} next; last (#{last.get('generation')}) was {last.get('verdict')}; {s['kept']} of {s['generations']} kept ({round(s['survival_rate'] * 100)}%)."


import re as _re

_QUESTION = _re.compile(r"\b(?:what|which) generation\b|\byour (?:lineage|generation|ancestors?|family tree|training (?:history|runs?)|previous generations?|earlier generations?)\b|"
                        r"\b(?:lineage|generations?)\b.{0,30}\b(?:you|echo|your)\b|\bhow many (?:times|generations)\b.{0,30}\b(?:trained|retrained|kept|discarded)\b|\bsurvival rate\b", _re.I)


def is_question(text: str) -> bool:
    """Is this a question about Echo's own lineage (his generation, his training history)? ("my generation", "the next generation of cats" are not.)"""
    return bool(_QUESTION.search(text or ""))


def note(path=None) -> str:
    """The one-time note for such a question (the owner OK'd the wiring 2026-11-18, Master Prompt section 9): the plain facts from state/lineage.jsonl, and the rule to say only those."""
    return (f"[Lineage (from my own log, plain facts only): {summary_line(path)} Each overnight training run makes a candidate generation; the safety gate keeps or discards it and either way it is "
            "written down. I say only what this shows: I never invent an ancestor, a number or a reason, and with no history yet I say so.]")


def deltas(current: dict, candidate: dict, keys) -> dict:
    """old -> new per gate key from the two measurement dicts (None where a number is missing)."""
    return {k: {"old": current.get(k), "new": candidate.get(k)} for k in keys}


# ---- Section 10 step 3: dream-window mortality (pure helpers; no queue is wired to them yet) ----
WINDOW_FALLBACK = (18, 22)     # hours, America/Chicago; the SOURCE OF TRUTH is dream_bridge/bridge/service.py DREAM_WINDOW (a test fails if this copy drifts)


def window(path=None) -> tuple[int, int]:
    """The dream window, read from the bridge's own source text (no import: that package has its own dependencies and side effects); the fallback copy is checked against it by a test."""
    try:
        m = re.search(r"^DREAM_WINDOW\s*=\s*\((\d+),\s*(\d+)\)", (ROOT / "dream_bridge" / "bridge" / "service.py").read_text(), re.M)
        if m:
            return (int(m[1]), int(m[2]))
    except OSError:
        pass
    return WINDOW_FALLBACK


def window_close(queued_at: float, win: tuple[int, int] | None = None) -> float:
    """When an item queued at `queued_at` (epoch seconds) expires: the window close (22:00 Chicago) of the day it was queued; an item queued after that day's close gets the NEXT close."""
    close_h = (win or window())[1]
    t = datetime.fromtimestamp(queued_at, TZ)
    close = t.replace(hour=close_h % 24, minute=0, second=0, microsecond=0)
    if close.timestamp() <= queued_at:
        from datetime import timedelta
        close = (t + timedelta(days=1)).replace(hour=close_h % 24, minute=0, second=0, microsecond=0)
    return close.timestamp()


def urgency(due: float, now: float | None = None, win: tuple[int, int] | None = None) -> float:
    """1 - time_left / window_length, kept in [0, 1]: 0 while far from the window, 1 at the close. Items closest to expiring rise."""
    w = win or window()
    length = max(1, (w[1] - w[0])) * 3600.0
    left = due - (now if now is not None else time.time())
    return round(min(1.0, max(0.0, 1.0 - left / length)), 4)


def split_expired(items: list[dict], now: float | None = None) -> tuple[list[dict], list[dict]]:
    """(still alive, expired) by each item's `due` (epoch seconds). Items without a due never expire. Pure: nothing is deleted here."""
    now = now if now is not None else time.time()
    alive, dead = [], []
    for it in items:
        (dead if isinstance(it.get("due"), (int, float)) and it["due"] <= now else alive).append(it)
    return alive, dead


def log_expiry(count: int, summary: str, path=None) -> dict:
    """Write an `expired` event (count + one-line summary), never silently: what he did not consolidate is gone, and the tree says so. Not a generation; tree() and stats() ignore it."""
    p = _p(path)
    ev = {"event": "expired", "generation": generation(p), "at": datetime.now(TZ).isoformat(timespec="seconds"), "count": int(count), "summary": _clean(summary)}
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as f:
        f.write(json.dumps(ev) + "\n")
    return ev


def expired_events(n: int = 10, path=None) -> list[dict]:
    return [r for r in _read(path) if r.get("event") == "expired"][-n:]
