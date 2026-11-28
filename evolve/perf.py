"""Self-optimisation, step 1-3 (Module 7): DETECT a delay, find the BOTTLENECK, and say what it is not. Reads Echo's own per-turn records (data/workspace.sqlite, read-only):
numbers and labels only, never message text. Plain statistics, no model call. diagnose(records) -> findings; each finding names the measured evidence and the stage to look at.
The brief's example was retrieval; the first real run found retrieval is NOT the bottleneck (see docs/evolve/STAGE6_REPORT.md) - the code reports whatever the data says."""
from __future__ import annotations

import json
import statistics
import time
from collections import defaultdict

from . import ro

MIN_TURNS = 30
SLOW_MS = 15_000
RETRIEVAL_SLOW_MS = 100          # a memory search taking longer than this is slow (Echo's own searches take ~10 ms)


def load(days: float = 14.0, root=None) -> list[dict]:
    from . import paths
    db = ro.open_ro((root or paths.ROOT) / "data" / "workspace.sqlite")
    try:
        return [json.loads(r[0]) for r in db.execute("SELECT record FROM turns WHERE started >= ? ORDER BY id", (time.time() - days * 86400,))]
    finally:
        db.close()


def _p(xs, q):
    xs = sorted(x for x in xs if x is not None)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else None


def _corr(xs, ys):
    pts = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    if len(pts) < 10:
        return None, None
    x, y = zip(*pts)
    mx, my = statistics.fmean(x), statistics.fmean(y)
    sxx = sum((a - mx) ** 2 for a in x)
    sxy = sum((a - mx) * (b - my) for a, b in pts)
    syy = sum((b - my) ** 2 for b in y)
    if not sxx or not syy:
        return None, None
    return round(sxy / (sxx * syy) ** 0.5, 2), round(sxy / sxx * 1000, 0)        # r, ms per 1,000 units of x


def diagnose(records: list[dict]) -> dict:
    llm = [r for r in records if r.get("route") == "llm" and r.get("first_ms")]
    out: dict = {"turns": len(records), "llm_turns": len(llm), "enough": len(llm) >= MIN_TURNS, "findings": []}
    if not out["enough"]:
        return out | {"why": f"needs {MIN_TURNS}+ model replies"}
    first = [r["first_ms"] for r in llm]
    out["first_word_ms"] = {"p50": _p(first, .5), "p90": _p(first, .9), "slow_share": round(sum(1 for f in first if f > SLOW_MS) / len(first), 3)}
    rec = [r["recall_ms"] for r in llm if r.get("recall_ms") is not None]
    out["retrieval_ms"] = {"p50": _p(rec, .5), "p90": _p(rec, .9), "max": max(rec) if rec else None}
    share = [r["recall_ms"] / r["first_ms"] for r in llm if r.get("recall_ms") is not None]
    out["retrieval_share_of_first_word"] = round(statistics.median(share), 3) if share else None
    r_tok, slope = _corr([r.get("prompt_tokens") for r in llm], first)
    out["prompt_tokens"] = {"p50": _p([r.get("prompt_tokens") for r in llm], .5), "p90": _p([r.get("prompt_tokens") for r in llm], .9)}
    out["first_word_vs_prompt_tokens"] = {"r": r_tok, "ms_per_1000_tokens": slope}
    F = out["findings"]
    # 1. where does the wait come from?
    if out["retrieval_share_of_first_word"] is not None and out["retrieval_share_of_first_word"] < 0.05:
        F.append({"id": "retrieval_not_bottleneck", "severity": "info", "stage": "retrieval",
                  "evidence": f"memory search median {out['retrieval_ms']['p50']} ms = {out['retrieval_share_of_first_word']:.1%} of the wait for the first word; p90 {out['retrieval_ms']['p90']} ms",
                  "meaning": "retrieval is not what makes Echo slow; optimising it would not be noticed"})
    if r_tok is not None and r_tok >= 0.4:
        F.append({"id": "prompt_reading", "severity": "high" if out["first_word_ms"]["p50"] > 3000 else "medium", "stage": "prompt size (model reads it before answering)",
                  "evidence": f"first word vs prompt tokens: r={r_tok}, about {slope:.0f} ms per 1,000 prompt tokens; prompt median {out['prompt_tokens']['p50']} tokens",
                  "meaning": "the wait is mostly the model reading the prompt; a smaller or more stable prompt is the lever"})
    # 2. cold paths
    by_cache: dict[str, list[int]] = defaultdict(list)
    for r in llm:
        by_cache[str((r.get("exec") or {}).get("cache") or "unknown")].append(r["first_ms"])
    out["by_cache_state"] = {k: {"n": len(v), "p50": _p(v, .5), "p90": _p(v, .9)} for k, v in by_cache.items() if len(v) >= 5}
    base = _p(first, .5)
    for k, st in out["by_cache_state"].items():
        if k.startswith(("disturbed", "break")) and st["p50"] and base and st["p50"] > 1.5 * base:
            F.append({"id": f"cold_{k.split(':')[0]}_{k.split(':')[-1]}", "severity": "medium", "stage": "prompt cache",
                      "evidence": f"after '{k}' the first word takes {st['p50']} ms (median) vs {base} ms normally, over {st['n']} replies",
                      "meaning": "this event makes the model re-read the prompt; avoid triggering it during conversation or warm up afterwards"})
    # 3. retrieval errors
    ms = [r["meaning_search"] for r in llm if r.get("meaning_search") is not None]
    out["meaning_search"] = {"turns": len(ms), "fell_back_to_keywords": sum(1 for m in ms if m is False)}
    if ms and out["meaning_search"]["fell_back_to_keywords"] / len(ms) >= 0.02:
        F.append({"id": "meaning_search_timeouts", "severity": "medium", "stage": "retrieval (query embedding)",
                  "evidence": f"{out['meaning_search']['fell_back_to_keywords']} of {len(ms)} searches ({out['meaning_search']['fell_back_to_keywords'] / len(ms):.1%}) gave up on meaning search (query vector over 1 s) and used keywords only",
                  "meaning": "retrieval quality drops on those turns; the embedding call shares Ollama with the busy model"})
    # 4. subjects (kinds of question) that are slow
    kinds: dict[str, list[int]] = defaultdict(list)
    for r in llm:
        kinds[str((r.get("exec") or {}).get("kind") or "unknown")].append(r["first_ms"])
    out["by_subject_kind"] = {k: {"n": len(v), "p50": _p(v, .5), "p90": _p(v, .9)} for k, v in kinds.items() if len(v) >= 8}
    for k, st in out["by_subject_kind"].items():
        if base and st["p50"] > 1.4 * base:
            F.append({"id": f"slow_subject_{k}", "severity": "medium", "stage": "per-subject", "evidence": f"'{k}' questions: median {st['p50']} ms vs {base} ms overall ({st['n']} replies)", "meaning": "this kind of question is consistently slower"})
    # 4b. since 2026-11-13 each turn records how long the model spent reading the prompt and loading: split the wait into model work and "everything else"
    timed = [r for r in llm if r.get("prompt_ms") is not None]
    out["wait_breakdown"] = {"turns_with_timing": len(timed)}
    if len(timed) >= MIN_TURNS:
        other = [max(0, r["first_ms"] - (r["prompt_ms"] or 0) - (r.get("load_ms") or 0)) for r in timed]
        model = [(r["prompt_ms"] or 0) + (r.get("load_ms") or 0) for r in timed]
        slow_t = [i for i, r in enumerate(timed) if r["first_ms"] > SLOW_MS]
        out["wait_breakdown"] |= {"model_reading_ms_p50": _p(model, .5), "other_ms_p50": _p(other, .5), "other_ms_p90": _p(other, .9),
                                  "slow_turns": len(slow_t), "slow_turns_where_other_dominates": sum(1 for i in slow_t if other[i] > model[i])}
        if slow_t and out["wait_breakdown"]["slow_turns_where_other_dominates"] / len(slow_t) >= 0.5:
            F.append({"id": "slow_tail_is_not_the_model", "severity": "high", "stage": "before the model starts (queue, searches, tools)",
                      "evidence": f"in {out['wait_breakdown']['slow_turns_where_other_dominates']} of {len(slow_t)} slow replies the model's own work (loading and reading the prompt) was LESS than the rest of the wait; 'other' p90 {out['wait_breakdown']['other_ms_p90']} ms",
                      "meaning": "the delay happens before the model starts: look at what else used the model at that moment, at searches and at tools"})
        elif slow_t:
            F.append({"id": "slow_tail_is_the_model", "severity": "medium", "stage": "model reading the prompt", "evidence": f"in {len(slow_t) - out['wait_breakdown']['slow_turns_where_other_dominates']} of {len(slow_t)} slow replies the model's own prompt reading and loading dominated the wait",
                      "meaning": "a smaller or more stable prompt is the lever"})
    # 5. what do the slowest replies have in common? (lift = how much more common a value is among slow replies than among the rest)
    slow = [r for r in llm if r["first_ms"] > SLOW_MS]
    fast = [r for r in llm if r["first_ms"] <= SLOW_MS]
    out["slow_tail"] = {"n": len(slow), "factors": []}
    if len(slow) >= 8 and fast:
        facts = {"speaker": lambda r: r.get("speaker"), "kind": lambda r: (r.get("exec") or {}).get("kind"),
                 "hour_of_day": lambda r: f"{time.localtime(r['started']).tm_hour // 4 * 4:02d}h-{time.localtime(r['started']).tm_hour // 4 * 4 + 4:02d}h",
                 "big_prompt": lambda r: (r.get("prompt_tokens") or 0) > 6500}
        for name, f in facts.items():
            for v in {f(r) for r in slow if f(r) is not None}:
                a, b = sum(1 for r in slow if f(r) == v) / len(slow), sum(1 for r in fast if f(r) == v) / len(fast)
                if a >= 0.15 and (b == 0 or a / b >= 1.5):
                    out["slow_tail"]["factors"].append({"factor": name, "value": str(v), "slow_share": round(a, 2), "other_share": round(b, 2), "lift": round(a / b, 1) if b else None})
        out["slow_tail"]["factors"].sort(key=lambda x: -(x["lift"] or 99))
        if out["slow_tail"]["factors"]:
            top = out["slow_tail"]["factors"][0]
            F.append({"id": "slow_tail", "severity": "medium", "stage": "unexplained by recorded fields",
                      "evidence": f"{len(slow)} of {len(llm)} replies (over {SLOW_MS // 1000} s) share: {top['factor']}={top['value']} ({top['slow_share']:.0%} of slow vs {top['other_share']:.0%} of the rest)",
                      "meaning": "the records can't say WHY these are slow (no timing for model queueing or cache misses); contention with other users of the model at the same time is the leading suspect, not proven. Next step: record model queue time per turn."})
    sev = {"high": 0, "medium": 1, "info": 2}
    F.sort(key=lambda f: sev[f["severity"]])
    return out


def conversation_active(within_s: float = 120.0, root=None, now: float | None = None) -> bool:
    """Has anyone talked to Echo in the last `within_s` seconds? (read-only look at the turn log). Used so Echo Evolve never competes with a live conversation for the model."""
    from . import paths
    try:
        db = ro.open_ro((root or paths.ROOT) / "data" / "memory.sqlite")
        try:
            r = db.execute("SELECT MAX(ts) FROM turns").fetchone()
        finally:
            db.close()
        return bool(r and r[0] and (now or time.time()) - r[0] < within_s)
    except Exception:  # noqa: BLE001
        return True                     # can't tell: assume busy (fail safe)


def proposals_from(d: dict, experiments: list | None = None) -> list[dict]:
    """Actionable findings become improvement proposals (text only; nothing is changed)."""
    plan = {
        "prompt_reading": ("Shrink or stabilise Echo's prompt", "Measure what makes up the ~5-6k-token prompt (instructions, people pack, notes, tool lists of loaded plugins, window) and trim the largest low-value part; "
                           "the 11-01 baseline prompt was 2,835 tokens.", ["core/server.py (build_messages)", "core/plugins.py (tool lists)"], "production"),
        "slow_tail": ("Record model queue time per turn to explain the slowest replies", "DONE 2026-11-13: each turn now records prompt_ms and load_ms; the remaining wait is derived. Re-check once ~30 turns exist.",
                      ["core/workspace.py", "core/server.py"], "production"),
        "meaning_search_timeouts": ("Make meaning search resilient to a busy model", "Retry the embedding once before giving up, and look at what else is using the model at those moments. A query-vector CACHE was already tested in isolation: it does not help enough (see benchmark).",
                                    ["memory/embed.py"], "production"),
    }
    out = []
    for f in d.get("findings", []):
        key = f["id"] if f["id"] in plan else None
        if key:
            t, sol, files, rc = plan[key]
            out.append({"title": f"Performance: {t}", "problem": f["evidence"], "solution": sol, "files": files, "deps": [], "benefits": f["meaning"],
                        "risks": "Touches the live reply path: benchmark in isolation, then the owner approves with the PIN.", "benchmark": json.dumps({"measured": d.get("first_word_ms"), "turns": d["llm_turns"], "experiments": experiments or []}),
                        "rollback": "git revert of the change; restore the pre-change snapshot (python -m evolve snapshot-restore).", "risk_class": rc})
    return out
