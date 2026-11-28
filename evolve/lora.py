"""Model-weight changes: the ONLY allowed path is a LoRA adapter, only after long-standing evidence, only with the PIN, and only through Echo's EXISTING pipeline
(core/daydream_train.py + core/lora_gguf.py, with its own switches and "undo training"). This module never trains anything and never touches weights: it checks the
evidence and records the owner's authorisation (valid 24 h, one use). Eligibility = enough kept training examples (config/echo.yaml daydream.training.min_examples), spread
over at least 14 days, AND measured conversation quality worse than the frozen baseline."""
from __future__ import annotations

import json
import sqlite3
import time

from . import audit, convo, paths, pin

MIN_SPAN_DAYS = 14
AUTH = lambda: paths.PROTECTED / "lora_authorization.json"      # noqa: E731


def _min_examples() -> int:
    try:
        import re
        t = (paths.ROOT / "config" / "echo.yaml").read_text()
        m = re.search(r"training:.*?min_examples:\s*(\d+)", t, re.S)
        return int(m.group(1)) if m else 50
    except OSError:
        return 50


def eligibility(root=None) -> dict:
    root = root or paths.ROOT
    out = {"eligible": False, "reasons": [], "min_examples": _min_examples(), "min_span_days": MIN_SPAN_DAYS}
    try:
        db = sqlite3.connect(f"file:{root / 'data' / 'daydream' / 'examples.sqlite'}?mode=ro", uri=True)
        n, first, last = db.execute("SELECT COUNT(*), MIN(at), MAX(at) FROM examples WHERE include=1").fetchone()
        db.close()
    except sqlite3.Error:
        n, first, last = 0, None, None
    span = ((last - first) / 86400) if first and last else 0
    out |= {"kept_examples": n, "span_days": round(span, 1)}
    if n < out["min_examples"]:
        out["reasons"].append(f"only {n} kept training examples, need {out['min_examples']}")
    if span < MIN_SPAN_DAYS:
        out["reasons"].append(f"examples span {span:.0f} days, need {MIN_SPAN_DAYS}")
    try:
        rep = convo.report(root)
        worse = [k for k, v in (rep["vs_baseline"].get("metrics") or {}).items() if v["verdict"] == "worse"]
        out["conversation_worse_than_baseline"] = worse
        if not worse:
            out["reasons"].append("conversation quality is not worse than the frozen baseline: no evidence of need")
    except Exception:  # noqa: BLE001
        out["reasons"].append("no conversation baseline to compare against")
    out["eligible"] = not out["reasons"]
    return out


def authorize(pin_code: str, root=None) -> dict:
    e = eligibility(root)
    if not e["eligible"]:
        return {"ok": False, "why": "not eligible: " + "; ".join(e["reasons"])}
    if not pin.verify(pin_code):
        return {"ok": False, "why": "pin refused"}
    paths.ensure()
    AUTH().write_text(json.dumps({"at": round(time.time()), "expires": round(time.time()) + 86400, "kept_examples": e["kept_examples"], "used": False}))
    audit.log("lora.authorized", actor="owner", examples=e["kept_examples"])
    return {"ok": True, "valid_for_h": 24, "note": "Recorded only. Training itself is started with Echo's existing daydream training switches; nothing here trains."}


def status(root=None) -> dict:
    try:
        a = json.loads(AUTH().read_text())
        a["valid"] = not a.get("used") and a.get("expires", 0) > time.time()
    except (OSError, ValueError):
        a = None
    return {"eligibility": eligibility(root), "authorization": a}
