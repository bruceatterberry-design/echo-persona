"""What makes Echo's replies slow? A read-only report from Echo's own logs (no model, no network, numbers only).

    .venv/bin/python scripts/prompt_report.py [YYYY-MM-DD, default today-7] [--logs DIR]

Reads logs/echo.log(.1,.2) and logs/com.echopersona.ollama.log and prints:
  1. replies: first-word time and prompt time (median / p90), reply length, how much of the prompt was new
  2. system-prompt changes: how many, and WHICH part changed (the five fingerprints added to the "prompt parts" line on 2026-11-25:
     personality+lessons / approved traits / context pack / conversation notes / carry-over), and what the next reply cost
  3. memory pressure at slow replies (swap_used_mb, mem_free_pct from the same line)
  4. model reloads per hour from Ollama's log (bursts = something is evicting Echo's model)
  5. background conversation re-reads (how many, how many were cold reads)
Lines from before the fingerprints existed are counted but cannot be broken down by part. Nothing private is printed:
only counts, times and rule names. Origin: docs/evolution/OPTIMIZATION_LEDGER.md (2026-11-25).
"""
from __future__ import annotations

import argparse
import re
import statistics as st
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARTS = ["personality+lessons", "traits", "context pack", "conversation notes", "carry-over"]
SLOW_MS = 15000


def q(v: list[float], p: float) -> float:
    v = sorted(v)
    return v[int(p * (len(v) - 1))] if v else float("nan")


def stats(v: list[float], unit: str = "ms", scale: float = 1.0) -> str:
    if not v:
        return "n=0"
    return f"n={len(v)} median {st.median(v) / scale:.1f} {unit}, p90 {q(v, .9) / scale:.1f} {unit}, max {max(v) / scale:.1f} {unit}"


def read_lines(logdir: Path, since: str) -> list[str]:
    out: list[str] = []
    for name in ("echo.log.2", "echo.log.1", "echo.log"):
        f = logdir / name
        if f.exists():
            out += [l for l in f.read_text(errors="ignore").splitlines() if l[:10] >= since]
    return out


PROMPT = re.compile(r"(\S+ \S+),\d+ .*prompt parts: system (\w+) \((\d+) chars\), history (\d+) msgs (\w+), tools (\w+)"
                    r"(?:, parts ((?:[0-9a-f]{4}/){4}[0-9a-f]{4}|-)(?: swap_used_mb=(\S+) mem_free_pct=(\S+))?)?")
TURN = re.compile(r"(\S+ \S+),\d+ .*turn ok .*first_token_ms=(\d+) prompt_tokens=(\d+) prompt_ms=(\d+) reply_tokens=(\d+)")
PREFIX = re.compile(r"prompt prefix: first change .*?; ~(\d+) of ~(\d+) tokens unchanged")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("since", nargs="?", default=str(date.today() - timedelta(days=7)))
    ap.add_argument("--logs", default=str(ROOT / "logs"))
    a = ap.parse_args()
    logdir = Path(a.logs)
    L = read_lines(logdir, a.since)
    turns, cur, pending_prefix = [], None, None
    for l in L:
        if (m := PROMPT.match(l)):
            parts = m[7] if m[7] and m[7] != "-" else None
            cur = dict(t=m[1], sys=m[2], chars=int(m[3]), parts=parts.split("/") if parts else None,
                       swap=m[8], free=m[9], new=None)
            pending_prefix = None
        elif (m := PREFIX.search(l)) and cur is not None:
            cur["new"] = int(m[2]) - int(m[1])
        elif (m := TURN.match(l)) and cur is not None:
            cur.update(first=int(m[2]), ptok=int(m[3]), pms=int(m[4]), rtok=int(m[5]))
            turns.append(cur)
            cur = None
    print(f"Echo prompt report since {a.since}: {len(turns)} replies ({sum(1 for t in turns if t['parts'])} with part fingerprints)\n")
    if not turns:
        print("no replies in the logs for that period")
        return
    print("1. Replies")
    print("   first word   :", stats([t["first"] for t in turns]))
    print("   prompt time  :", stats([t["pms"] for t in turns]))
    print("   prompt tokens:", stats([t["ptok"] for t in turns], "tok"))
    print("   new tokens   :", stats([t["new"] for t in turns if t["new"] is not None], "tok"))
    print("   slow (>=15 s):", f"{sum(1 for t in turns if t['first'] >= SLOW_MS)} of {len(turns)}")

    print("\n2. System-prompt changes (each costs a cold re-read, ~30 s on this Mac, unless pre-read in quiet time)")
    ch, by_part, cost = 0, Counter(), defaultdict(list)
    unknown = 0
    for a_, b_ in zip(turns, turns[1:]):
        if a_["sys"] == b_["sys"]:
            continue
        ch += 1
        if a_["parts"] and b_["parts"]:
            diff = [PARTS[i] for i in range(5) if a_["parts"][i] != b_["parts"][i]]
            for d in diff or ["(whole-block hash only)"]:
                by_part[d] += 1
            cost["changed"].append(b_["pms"])
        else:
            unknown += 1
            cost["changed (no fingerprints)"].append(b_["pms"])
    same = [b_["pms"] for a_, b_ in zip(turns, turns[1:]) if a_["sys"] == b_["sys"]]
    print(f"   changes: {ch} in {len(turns)} replies; {unknown} from before the fingerprints (part unknown)")
    for k, v in by_part.most_common():
        print(f"     part changed: {k}: {v}")
    for k, v in cost.items():
        print(f"   reply right after ({k}): prompt time {stats(v)}")
    print(f"   reply with no change         : prompt time {stats(same)}")

    print("\n3. Memory pressure at slow vs normal replies (needs the fields added 2026-11-25)")
    with_mem = [t for t in turns if t["swap"] and t["swap"] != "?"]
    if not with_mem:
        print("   no replies with memory readings yet")
    else:
        for name, grp in (("slow (>=15 s)", [t for t in with_mem if t["first"] >= SLOW_MS]), ("normal", [t for t in with_mem if t["first"] < SLOW_MS])):
            sw = [float(t["swap"]) for t in grp]
            fr = [float(t["free"]) for t in grp if t["free"] and t["free"] != "?"]
            print(f"   {name:14s}: n={len(grp)} swap used median {st.median(sw):.0f} MB" + (f", free memory median {st.median(fr):.0f}%" if fr else ""))

    print("\n4. Ollama model loads per hour (normal: 0-1; a burst means Echo's model is being pushed out)")
    ol = logdir / "com.echopersona.ollama.log"
    if ol.exists():
        per = Counter()
        for l in ol.read_text(errors="ignore").splitlines():
            m = re.search(r"time=(\d{4}-\d\d-\d\d)T(\d\d).*loading model via llama-server", l)
            if m and m[1] >= a.since:
                per[f"{m[1]} {m[2]}h"] += 1
        bursts = {k: v for k, v in per.items() if v >= 6}
        print(f"   loads: {sum(per.values())} in {len(per)} hours; hours with 6 or more: {dict(sorted(bursts.items())) or 'none'}")
    else:
        print("   no Ollama log found")

    print("\n5. Background conversation re-reads")
    rr = defaultdict(list)
    for l in L:
        if (m := re.search(r"conversation re-read \(([^;)]+)[^)]*\): (\d+) ms", l)):
            rr[m[1]].append(int(m[2]))
    for k, v in sorted(rr.items()):
        print(f"   {k:14s}: {len(v)} re-reads, {sum(1 for x in v if x >= 10000)} cold (>=10 s), median {st.median(v) / 1000:.1f} s")
    if not rr:
        print("   none logged")


if __name__ == "__main__":
    main()
