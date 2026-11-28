"""How fast is the first word, from Echo's own log (no model, no network, numbers only).

    .venv/bin/python scripts/speed_report.py [since-date or datetime, default 2026-11-13] [--split 2026-11-19T12:09]

Groups every "turn ok" line by whether the turn carried tools (the line before it, "prompt parts ... tools yes|no") and
whether the previous turn did, and shows the share of slow turns (15 s or more) and of all waiting time they cause.
--split: print the same table before and after that moment (the speed changes of 2026-11-19: stable_tools, quiet_batch).
"""
import re
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

LOG = Path(__file__).resolve().parents[1] / "logs" / "echo.log"


def turns(since: str):
    cur, out = None, []
    for line in LOG.read_text(errors="ignore").splitlines():
        if line < since:
            continue
        m = re.search(r"prompt parts: .*tools (yes|no)", line)
        if m:
            cur = m[1] == "yes"
        m = re.search(r"turn ok.*first_token_ms=(\d+) prompt_tokens=(\d+) prompt_ms=(\d+)", line)
        if m and cur is not None:
            out.append({"at": line[:19].replace(" ", "T"), "tools": cur, "first": int(m[1]) / 1000, "read": int(m[3]) / 1000})
            cur = None
    return out


def table(ts: list[dict], title: str):
    print(f"\n{title}: {len(ts)} turns")
    if not ts:
        return
    allw = sum(t["first"] for t in ts)
    slow = [t for t in ts if t["first"] >= 15]
    print(f"  median {st.median(t['first'] for t in ts):.1f}s   slow (>=15s): {len(slow)} ({100 * len(slow) / len(ts):.0f}%) "
          f"= {100 * sum(t['first'] for t in slow) / allw:.0f}% of all waiting")
    g = defaultdict(list)
    for i, t in enumerate(ts):
        g[("tools" if t["tools"] else "plain", "after tools" if i and ts[i - 1]["tools"] else "after plain")].append(t["first"])
    for k, v in sorted(g.items()):
        v.sort()
        print(f"  {k[0]:5} {k[1]:12} n={len(v):3}  median {st.median(v):5.1f}s  p90 {v[max(0, int(len(v) * .9) - 1)]:5.1f}s  "
              f">=15s: {100 * sum(x >= 15 for x in v) / len(v):3.0f}%")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    since = args[0] if args else "2026-11-13"
    ts = turns(since)
    if "--split" in sys.argv:
        at = sys.argv[sys.argv.index("--split") + 1]
        table([t for t in ts if t["at"] < at], f"before {at}")
        table([t for t in ts if t["at"] >= at], f"after {at}")
    else:
        table(ts, f"since {since}")
