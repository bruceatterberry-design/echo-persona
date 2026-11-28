"""Metacognitive monitor, conversation part (Module 4). Measures how Echo is actually talking, from the conversation log, with plain counting:
no model call, no random variation, nothing written to Echo's memory. Existing components it builds on: scripts/bench_variety.py (same opener and
near-duplicate definitions, so numbers are comparable), core/metacog.py, core/longterm.py (latency records), core/dialogue.py (EDIM keeps the live state).

measure(turns, timings) -> metrics dict.   compare(base, now) -> per-metric change.   proposals_from(metrics) -> improvement ideas (text only).
the loved one's school work is left out of every sample. NOT measured (no objective test exists yet): inappropriate topic transitions, missed useful questions."""
from __future__ import annotations

import difflib
import re
import statistics
from collections import Counter

from core import privacy

WORD = re.compile(r"[a-z0-9']+")
ACK = re.compile(r"^\s*(?:\W*)(?:sure|of course|absolutely|certainly|great question|good question|got it|i understand|i see|understood|no problem|right|okay|ok|"
                 r"thanks? for (?:asking|sharing|that)|that'?s (?:a )?(?:great|good|interesting|fascinating) (?:question|point|thought))\b[ ,.!-]*", re.I)
STOP = set("a an the and or but if so of to in on at by for with from as is are was were be been am do does did have has had i me my we you your he she it its they this that these those there here what which who not no yes just very can could would should will may might one some any all more so then than i'm it's that's you're don't".split())
MIN_REPLIES = 30
LONG_WORDS, SHORT_USER = 80, 8


def _words(t: str) -> list[str]:
    return WORD.findall((t or "").lower())


def _pct(xs: list[float], p: float):
    xs = sorted(x for x in xs if x is not None)
    return xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))] if xs else None


def _sim(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def clean(turns: list[dict]) -> list[dict]:
    """Drop the loved one's school work and empty turns; keep order."""
    return [t for t in turns if t.get("role") in ("user", "assistant") and (t.get("content") or "").strip() and not privacy.is_private(t["content"])]


def measure(turns: list[dict], timings: list[dict] | None = None, top: int = 8) -> dict:
    turns = clean(turns)
    replies = [t["content"].strip() for t in turns if t["role"] == "assistant"]
    n = len(replies)
    out: dict = {"replies": n, "enough": n >= MIN_REPLIES}
    if not n:
        return out | {"min_replies": MIN_REPLIES}
    opens = [" ".join(_words(r)[:3]) for r in replies]
    out["opener_reuse"] = round(sum(1 for i in range(1, n) if opens[i] and opens[i] in opens[max(0, i - 3):i]) / max(1, n - 1), 3)
    out["near_duplicates"] = round(sum(1 for i in range(1, n) if any(_sim(replies[i].lower(), replies[j].lower()) >= 0.75 for j in range(max(0, i - 3), i))) / max(1, n - 1), 3)
    out["acknowledgment_openers"] = round(sum(1 for r in replies if ACK.match(r)) / n, 3)
    out["question_endings"] = round(sum(1 for r in replies if r.rstrip().endswith("?")) / n, 3)
    # repeated phrases: 4-word runs (not mostly filler) found in several different replies
    grams: Counter = Counter()
    for r in replies:
        w = _words(r)
        grams.update({" ".join(w[i:i + 4]) for i in range(len(w) - 3) if sum(x not in STOP for x in w[i:i + 4]) >= 2})
    rep = [(g, c) for g, c in grams.most_common(60) if c >= max(3, round(n * 0.04))][:top]
    out["repeated_phrases"] = [{"phrase": g, "replies": c} for g, c in rep]
    out["replies_with_repeated_phrase"] = round(sum(1 for r in replies if any(g in " ".join(_words(r)) for g, _ in rep)) / n, 3) if rep else 0.0
    # sentence openers ("structure"): the first two words of each sentence
    sent_open: Counter = Counter()
    total_s = 0
    for r in replies:
        for s in re.split(r"(?<=[.!?])\s+", r):
            w = _words(s)
            if len(w) >= 3:
                sent_open[" ".join(w[:2])] += 1
                total_s += 1
    out["top_sentence_openers"] = [{"opener": o, "share": round(c / max(1, total_s), 3)} for o, c in sent_open.most_common(5)]
    # length
    lens = [len(_words(r)) for r in replies]
    out["words_per_reply"] = {"median": statistics.median(lens), "p90": _pct(lens, 0.9)}
    pairs, rep_q = [], 0
    last_user: list[str] = []
    for t in turns:
        if t["role"] == "user":
            u = t["content"]
            if any(_sim(u.lower(), p.lower()) >= 0.8 for p in last_user[-6:]) and len(_words(u)) >= 3:
                rep_q += 1
            last_user.append(u)
            pairs.append([u, None])
        elif pairs and pairs[-1][1] is None:
            pairs[-1][1] = t["content"]
    pr = [(len(_words(u)), len(_words(a))) for u, a in pairs if a]
    out["long_reply_to_short_message"] = round(sum(1 for u, a in pr if u < SHORT_USER and a > LONG_WORDS) / max(1, len(pr)), 3)
    out["reply_to_message_ratio_median"] = round(statistics.median([a / max(1, u) for u, a in pr]), 2) if pr else None
    out["user_repeated_themselves"] = round(rep_q / max(1, len(pairs)), 3)      # a person asking the same thing again: a possible missed answer or lost context
    if timings:
        f = [t["first_ms"] for t in timings if t.get("first_ms")]
        tt = [t["total_ms"] for t in timings if t.get("total_ms")]
        out["latency_ms"] = {"samples": len(f), "first_word_median": _pct(f, 0.5), "first_word_p90": _pct(f, 0.9), "total_median": _pct(tt, 0.5)}
    out["not_measured"] = ["inappropriate topic transitions", "missed opportunities for useful questions"]
    return out


LOWER_IS_BETTER = ("opener_reuse", "near_duplicates", "acknowledgment_openers", "replies_with_repeated_phrase", "long_reply_to_short_message", "user_repeated_themselves")


def compare(base: dict, now: dict, tol: float = 0.02) -> dict:
    """Per-metric change vs a baseline: better / worse / same (needs enough replies on both sides)."""
    if not (base.get("enough") and now.get("enough")):
        return {"comparable": False, "why": f"needs {MIN_REPLIES}+ replies on both sides ({base.get('replies', 0)} and {now.get('replies', 0)})"}
    out = {}
    for k in LOWER_IS_BETTER:
        d = round(now[k] - base[k], 3)
        out[k] = {"base": base[k], "now": now[k], "change": d, "verdict": "same" if abs(d) <= tol else ("better" if d < 0 else "worse")}
    for k in ("median", "p90"):
        b, c = base["words_per_reply"][k], now["words_per_reply"][k]
        out[f"words_{k}"] = {"base": b, "now": c, "change": c - b, "verdict": "same" if abs(c - b) <= max(2, 0.1 * b) else ("better" if c < b else "worse")}
    bl, nl = (base.get("latency_ms") or {}).get("first_word_median"), (now.get("latency_ms") or {}).get("first_word_median")
    if bl and nl:
        out["first_word_median_ms"] = {"base": bl, "now": nl, "change": nl - bl, "verdict": "same" if abs(nl - bl) <= 0.15 * bl else ("better" if nl < bl else "worse")}
    return {"comparable": True, "metrics": out}


THRESHOLDS = {"opener_reuse": 0.15, "near_duplicates": 0.05, "acknowledgment_openers": 0.10, "replies_with_repeated_phrase": 0.30,
              "long_reply_to_short_message": 0.10, "user_repeated_themselves": 0.08}
IDEAS = {
    "opener_reuse": "Echo begins consecutive replies the same way. Idea: add a short, measured rule that avoids reusing the last three openers (rules only, no random variation).",
    "near_duplicates": "Some replies are almost copies of one of the previous three. Idea: detect and ask the model once to answer differently, only when similarity is high.",
    "acknowledgment_openers": "Many replies start with a filler acknowledgment (Sure / Of course / Got it). Idea: drop the filler opener in the reply post-check.",
    "replies_with_repeated_phrase": "The same phrases recur across many replies. Idea: add the top repeated phrases to a 'don't open with' list in Echo's conversation rules (the owner approves the wording).",
    "long_reply_to_short_message": "Long replies to very short messages. Idea: tighten the length guidance for short, casual messages.",
    "user_repeated_themselves": "People repeat their question soon after asking it. Idea: review those turns for missed answers or lost context (retrieval check).",
}


def proposals_from(m: dict) -> list[dict]:
    """Improvement ideas where a measure crosses its threshold. Text only: nothing is changed by creating one."""
    if not m.get("enough"):
        return []
    out = []
    for k, lim in THRESHOLDS.items():
        v = m.get(k)
        if v is not None and v > lim:
            out.append({"title": f"Conversation: {k.replace('_', ' ')} is {v:.0%}", "problem": f"{k} = {v} (threshold {lim}) over {m['replies']} replies.",
                        "solution": IDEAS[k], "files": [], "deps": [], "benefits": "Measurably less repetitive conversation.",
                        "risks": "Changes to reply rules touch the live conversation path; test against the baseline first.",
                        "benchmark": "Re-measure with python -m evolve convo; compare against the frozen baseline.",
                        "rollback": "Revert the rule change (git) and restart core.", "risk_class": "production"})
    return out


# ---- reading the real logs (read-only) and the frozen baseline ----
def load(replies: int = 200, root=None) -> tuple[list[dict], list[dict]]:
    """The last `replies` assistant replies (with the user turns between) and the matching latency records."""
    from . import paths, ro
    root = root or paths.ROOT
    db = ro.open_ro(root / "data" / "memory.sqlite")
    try:
        rows = [dict(r) for r in db.execute("SELECT role, content, ts FROM turns ORDER BY id")]
    finally:
        db.close()
    idx = [i for i, r in enumerate(rows) if r["role"] == "assistant"]
    turns = rows[idx[-replies] - 1 if len(idx) >= replies and idx[-replies] > 0 else 0:] if idx else []
    timings: list[dict] = []
    try:
        w = ro.open_ro(root / "data" / "workspace.sqlite")
        since = turns[0]["ts"] if turns else 0
        timings = [{"first_ms": r[0], "total_ms": r[1]} for r in w.execute("SELECT first_ms, total_ms FROM turns WHERE started >= ?", (since,))]
        w.close()
    except Exception:  # noqa: BLE001
        pass
    return turns, timings


def baseline() -> dict | None:
    import json
    from . import store
    with store.conn() as c:
        r = c.execute("SELECT value FROM meta WHERE key='convo_baseline'").fetchone()
    return json.loads(r[0]) if r else None


def freeze_baseline(root=None, replies: int = 200, force: bool = False) -> dict:
    """Freeze THIS window as the baseline to compare future conversation against. Refuses to overwrite one unless forced (the owner's call)."""
    import json
    import time
    from . import audit, store
    if baseline() and not force:
        return {"ok": False, "why": "a baseline is already frozen"}
    turns, timings = load(replies, root)
    m = measure(turns, timings)
    if not m["enough"]:
        return {"ok": False, "why": f"only {m['replies']} replies; needs {MIN_REPLIES}"}
    m["frozen_at"] = round(time.time())
    with store.conn() as c:
        c.execute("INSERT OR REPLACE INTO meta VALUES ('convo_baseline', ?)", (json.dumps(m),))
    audit.log("convo.baseline_frozen", replies=m["replies"])
    return {"ok": True, "replies": m["replies"]}


def report(root=None, replies: int = 200, make_proposals: bool = False) -> dict:
    """Current measures, change vs the frozen baseline, and (optionally) pending improvement proposals for anything over threshold."""
    from . import proposals
    turns, timings = load(replies, root)
    now = measure(turns, timings)
    base = baseline()
    out = {"now": now, "baseline": {k: base[k] for k in ("replies", "frozen_at")} if base else None,
           "vs_baseline": compare(base, now) if base else {"comparable": False, "why": "no baseline frozen yet"}}
    if make_proposals:
        out["proposals_created"] = [i for i in (proposals.add(p) for p in proposals_from(now)) if i]
    return out
