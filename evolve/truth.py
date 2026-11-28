"""What is actually running (Phase 7, 2026-11-24): each piece of Echo's cognitive pathway with its SWITCH and the EVIDENCE that it acted.

Evolve's module list says what is built and tested. This says what is happening: for each feature the real switch (config/evolution.json, config/edim.json), and how
many of the last N days' conversation turns carry that feature's own trace (hints in data/workspace.sqlite, read-only; labels and counts only, never words).
Verdicts, in plain words:
  executing   the switch is on AND the feature's trace appears in recent turns
  on_idle     the switch is on, but no trace in the window: either nothing needed it, or it is not working. Not claimed as working.
  shadow      it decides and records but changes nothing (cards: shadow)
  off         the switch is off
  no_trace    on, but this feature leaves no per-turn trace, so this view cannot confirm it acted (said so, not guessed)
A switch can be on while the process still runs old code: the view also says when core started, and whether config changed after that (restart needed).
Pure reading. Changes nothing. Never raises: a failure becomes an 'unknown' row.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOW_DAYS = 7

# id, plain name, where the switch lives, the hint names that are its trace (None = leaves no per-turn trace).
# RAN_ONLY: hints that show a feature RAN on a turn but decided to do nothing; they never count as acting.
RAN_ONLY = {"cards": ["card_none"]}
COMPONENTS = [
    ("conv_bound", "This conversation beats older notes", ("evolution", "conv_bound"), ["conv_first"]),
    ("variety", "Variety note (avoid repeating himself)", ("evolution", "variety"), ["variety"]),
    ("honesty", "Honesty note (promised action nothing did)", ("evolution", "honesty"), ["honesty_note"]),
    ("speaker", "Speaker-change note", ("always", None), ["speaker_change"]),
    ("cards", "Topic cards", ("evolution", "cards"), ["card_show", "card_keep", "card_replace", "card_restore", "card_close"]),
    ("presence", "Camera presence note", ("evolution", "presence"), ["presence_note"]),
    ("interrupt", "Remembers what was actually heard after an interruption", ("evolution", "interrupt"), ["interrupted_note"]),
    ("insights", "Dream insights (approved by a person only)", ("evolution", "insights"), ["insight"]),
    ("goals", "Goals note", ("evolution", "goals"), ["goal_note"]),
    ("premise", "Arithmetic premise check", ("evolution", "premise"), ["premise_note"]),
    ("related", "Relations in retrieval", ("evolution", "related"), None),
    ("feeling", "Feeling (advisory prediction)", ("edim", "feeling"), None),
    ("awareness", "Awareness", ("edim", "awareness"), None),
]
LABEL = {"executing": "Running and seen acting", "on_idle": "On, not seen acting", "shadow": "Shadow (records only)", "off": "Off", "no_trace": "On (no trace to confirm)", "unknown": "Unknown"}


def _json(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def _switch(kind: str, key: str | None, ev: dict, edim: dict):
    if kind == "always":
        return True
    v = (ev if kind == "evolution" else edim).get(key)
    return v


def _hint_counts(db: Path, days: int, now: float) -> tuple[int, dict, dict]:
    """(turns in the window, {hint: turns carrying it}, {hint: last time})."""
    cnt: dict = {}
    last: dict = {}
    n = 0
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
    try:
        for rec, started in con.execute("SELECT record, started FROM turns WHERE started > ?", (now - days * 86400,)):
            n += 1
            try:
                hints = json.loads(rec).get("hints") or []
            except ValueError:
                continue
            for h in set(hints):
                cnt[h] = cnt.get(h, 0) + 1
                last[h] = max(last.get(h, 0), started)
    finally:
        con.close()
    return n, cnt, last


def verdict(switch, traces: list[str] | None, cnt: dict) -> str:
    if switch in (False, None, "off", 0):
        return "off"
    if switch == "shadow":
        return "shadow"
    if traces is None:
        return "no_trace"
    return "executing" if any(cnt.get(t) for t in traces) else "on_idle"


def snapshot(root: Path = ROOT, now: float | None = None, days: int = WINDOW_DAYS) -> dict:
    now = now or time.time()
    ev, edim = _json(root / "config" / "evolution.json"), _json(root / "config" / "edim.json")
    out = {"generated": now, "window_days": days, "turns": None, "components": [], "labels": LABEL}
    try:
        n, cnt, last = _hint_counts(root / "data" / "workspace.sqlite", days, now)
    except Exception:  # noqa: BLE001
        out["components"] = [{"id": c[0], "name": c[1], "verdict": "unknown", "why": "The turn traces could not be read."} for c in COMPONENTS]
        return out
    out["turns"] = n
    for cid, name, (kind, key), traces in COMPONENTS:
        sw = _switch(kind, key, ev, edim)
        v = verdict(sw, traces, cnt)
        seen = sum(cnt.get(t, 0) for t in (traces or []))
        ran = sum(cnt.get(t, 0) for t in RAN_ONLY.get(cid, []))
        lt = max((last.get(t, 0) for t in (traces or [])), default=0)
        why = {"off": "The switch is off.",
               "shadow": "It decides and records, but nothing it decides is shown or used.",
               "no_trace": "The switch is on. This feature leaves no per-turn trace, so I cannot confirm from here that it acted.",
               "on_idle": (f"The switch is on and it ran on {ran} of {n} turns in the last {days} days, but every time it decided to do nothing. Not claimed as working." if ran else
                           f"The switch is on, but none of the {n} conversation turns in the last {days} days carries its trace. Either nothing needed it, or it is not working: not claimed as working."),
               "executing": f"The switch is on and its trace is on {seen} of {n} turns in the last {days} days."}[v]
        out["components"].append({"id": cid, "name": name, "switch": sw if isinstance(sw, (bool, str)) or sw is None else str(sw), "verdict": v, "seen": seen, "ran_only": ran,
                                  "last": lt or None, "why": why})
    return out


# ---------------------------------------------------------------- daily record, trend alerts, module activity
KEEP_DAYS = 60
ALERT_AFTER_DAYS = 3        # this many daily records in a row with the switch on, enough turns, and no trace ...
ALERT_MIN_TURNS = 5         # ... (a day with fewer turns than this proves nothing) ...
ALERT_LOOKBACK = 30         # ... after the feature WAS seen acting in a daily record within this many days


def _folder(root: Path) -> Path:
    return root / "data" / "evolve" / "truth"


def daily(root: Path = ROOT, now: float | None = None) -> dict | None:
    """One compact record: per feature the switch, whether it was seen acting in the last 24 h and in the window. Counts only."""
    now = now or time.time()
    snap = snapshot(root, now)
    if snap["turns"] is None:
        return None
    try:
        n1, cnt1, _ = _hint_counts(root / "data" / "workspace.sqlite", 1, now)
    except Exception:  # noqa: BLE001
        return None
    comps = {}
    for cid, _name, _sw, traces in COMPONENTS:
        c = next(x for x in snap["components"] if x["id"] == cid)
        comps[cid] = {"switch": c["switch"], "verdict": c["verdict"], "seen7": c["seen"], "seen1": sum(cnt1.get(t, 0) for t in (traces or []))}
    return {"date": time.strftime("%Y%m%d", time.localtime(now)), "at": now, "turns7": snap["turns"], "turns1": n1, "components": comps}


def save_daily(root: Path = ROOT, now: float | None = None) -> bool:
    """Write today's record if it is not there yet (so the history starts by itself). Never raises."""
    try:
        now = now or time.time()
        d = _folder(root)
        d.mkdir(parents=True, exist_ok=True)
        f = d / (time.strftime("%Y%m%d", time.localtime(now)) + ".json")
        if f.exists():
            return False
        rec = daily(root, now)
        if rec is None:
            return False
        f.write_text(json.dumps(rec))
        for old in sorted(d.glob("*.json"))[:-KEEP_DAYS]:
            old.unlink(missing_ok=True)
        return True
    except Exception:  # noqa: BLE001
        return False


def history(root: Path = ROOT) -> list[dict]:
    out = []
    for f in sorted(_folder(root).glob("*.json")):
        try:
            out.append(json.loads(f.read_text()))
        except (OSError, ValueError):
            continue
    return out


def alerts(root: Path = ROOT, now: float | None = None) -> dict:
    """Trend alerts from the daily records: a switch that is on, with turns happening, whose trace vanished after it had been seen acting.
    Also notes switches that were flipped between records. Honest about how little history there is."""
    hist = history(root)
    out = {"days_recorded": len(hist), "needs_history": max(0, ALERT_AFTER_DAYS - len(hist)), "items": []}
    names = {c[0]: c[1] for c in COMPONENTS}
    if len(hist) >= 2:
        for cid, name in names.items():
            a, b = hist[-2]["components"].get(cid), hist[-1]["components"].get(cid)
            if a and b and a["switch"] != b["switch"]:
                out["items"].append({"id": cid, "kind": "switch_changed", "text": f"{name}: the switch changed from {a['switch']} to {b['switch']} since the previous record."})
    if len(hist) >= ALERT_AFTER_DAYS:
        recent = hist[-ALERT_AFTER_DAYS:]
        earlier = hist[:-ALERT_AFTER_DAYS][-ALERT_LOOKBACK:]
        for cid, name in names.items():
            cs = [r["components"].get(cid) for r in recent]
            if any(c is None for c in cs) or not all(c["switch"] not in (False, None, "off", "shadow") and c["seen1"] == 0 for c in cs):
                continue
            if any(r["turns1"] < ALERT_MIN_TURNS for r in recent):
                continue
            was = [r for r in earlier if (r["components"].get(cid) or {}).get("seen1", 0) > 0]
            if was:
                out["items"].append({"id": cid, "kind": "trace_vanished", "text": f"{name}: on, but not seen acting for {ALERT_AFTER_DAYS} days in a row (last seen {was[-1]['date']}) while conversations continued. It may be broken."})
    return out


# which audit events belong to which Evolve module (for "last recorded activity"; a module with none is said to have none)
EVENT_MODULE = [("orchestrator.", "orchestrator"), ("security.", "security"), ("suspended", "security"), ("resumed", "security"), ("supervisor.", "security"),
                ("protected.", "security"), ("recovery.", "security"), ("models.", "models"), ("curiosity.", "curiosity"), ("dream.", "dream"), ("social.", "social"),
                ("experiment", "optimizer"), ("snapshot.", "optimizer"), ("convo.", "metacog"), ("reflect.", "memory"), ("procedures.", "memory"),
                ("lesson.", "memory"), ("candidate.", "curiosity"), ("proposal.", "foundation"), ("decision", "foundation"), ("ops.", "foundation"), ("pin.", "foundation")]


def modules_activity(root: Path = ROOT, now: float | None = None) -> dict:
    """For each Evolve module: when Evolve's own audit log last recorded something for it, and how many events in the last 7 days. Reading only."""
    now = now or time.time()
    last: dict = {}
    n7: dict = {}
    try:
        with open(root / "data" / "evolve" / "audit.jsonl") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                ev = str(r.get("event", ""))
                mod = next((m for p, m in EVENT_MODULE if ev.startswith(p)), None)
                if mod:
                    t = float(r.get("t") or 0)
                    last[mod] = max(last.get(mod, 0), t)
                    if now - t <= 7 * 86400:
                        n7[mod] = n7.get(mod, 0) + 1
    except OSError:
        return {}
    return {m: {"last": last.get(m), "events7": n7.get(m, 0)} for m in {x[1] for x in EVENT_MODULE}}
