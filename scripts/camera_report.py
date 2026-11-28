"""One-page report on the outside camera (the owner, 2026-11-19): how much it MOVES (wear on the mechanism), what the night sweeps found, who was recognised, and what was nodded and texted.

    python3 scripts/camera_report.py [days]        # default 3 days; standard library only; no picture, no name of anyone outside the family leaves this Mac
"""
from __future__ import annotations

import collections
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
W = ROOT / "data" / "watch"


def jl(p: Path) -> list[dict]:
    try:
        return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def day(s: str) -> str:
    return (s or "")[:10]


def main(days: int = 3) -> str:
    today = time.strftime("%Y-%m-%d")
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - (days - 1) * 86400))
    out = [f"CAMERA REPORT  (last {days} day{'s' if days != 1 else ''}, to {today})", ""]
    # moves: the camera service's own schedule (the log has times only, so count by the log's day markers) + moves made by the sweep/follow program
    sched = len(re.findall(r"camera -> ", (ROOT / "logs" / "com.echopersona.watch.log").read_text(errors="ignore"))) if (ROOT / "logs" / "com.echopersona.watch.log").exists() else 0
    mine = collections.Counter(day(r.get("at", "")) for r in jl(W / "moves.jsonl") if day(r.get("at", "")) >= cutoff)
    out.append("MOVEMENT (wear on the mechanism)")
    out.append(f"  moves made by the sweep / follow-me / nods: " + (", ".join(f"{d}: {n}" for d, n in sorted(mine.items())) or "none logged yet"))
    out.append(f"  moves by the normal schedule in the whole current log: {sched} (the log spans several days; about 3 an hour is the usual rate)")
    # sweeps
    sw = [r for r in jl(W / "sweeps.jsonl") if day(r.get("at", "")) >= cutoff]
    out += ["", f"NIGHT SWEEPS: {len(sw)}"]
    for r in sw[-8:]:
        out.append(f"  {r['at'][5:16]}  {r.get('seconds', '?')} s, {r.get('moves', '?')} moves, people {r.get('people', 0)}, pests {len(r.get('pests', []))}, vehicles {r.get('vehicles', '?')}")
    # recognition
    out += ["", "RECOGNITION (camera visits, newest first)"]
    try:
        c = sqlite3.connect(ROOT / "data" / "faces" / "faces.sqlite", timeout=5)
        rows = c.execute("""SELECT s.at, s.view, s.kind, COALESCE(p.name,'unnamed'), s.status FROM subjects s LEFT JOIN people p ON p.id=s.person
                            WHERE s.kind='person' AND s.at>=? GROUP BY s.track ORDER BY s.at DESC LIMIT 12""", (cutoff,)).fetchall()
        named = collections.Counter(r[3] for r in rows)
        waiting = c.execute("select count(distinct track) from subjects where status in ('unknown','auto')").fetchone()[0]
        out.append("  " + (", ".join(f"{n}: {k}" for n, k in named.most_common()) or "no people seen") + f"   (waiting for a name: {waiting} visits)")
        for r in rows[:6]:
            out.append(f"  {r[0][5:16]}  {r[1]:<13} {r[3]} ({r[4]})")
    except sqlite3.Error:
        out.append("  (the recognition database isn't readable)")
    # nods and texts
    st = {}
    try:
        st = json.loads((W / "hello_state.json").read_text())
    except (OSError, ValueError):
        pass
    gl = [r for r in jl(ROOT / "data" / "greetings" / "log.jsonl") if day(r.get("at", "")) >= cutoff and "text" in r]
    out += ["", "NODS AND TEXTS", f"  camera nods (last per person): " + (", ".join(f"{k} {time.strftime('%m-%d %H:%M', time.localtime(v))}" for k, v in (st.get('last') or {}).items()) or "none yet"),
            f"  texts sent: {sum(1 for r in gl if r.get('sent'))}, held back: {sum(1 for r in gl if not r.get('sent'))}"]
    f = {}
    try:
        f = json.loads((W / "follow_status.json").read_text())
    except (OSError, ValueError):
        pass
    if f:
        out.append(f"  last follow request: {f.get('who')} - {f.get('state')} ({time.strftime('%m-%d %H:%M', time.localtime(f.get('at', 0)))})")
    al = [r for r in jl(W / "alerts.jsonl") if day(r.get("at", "")) >= cutoff]
    out += ["", f"ALERTS: {len(al)}"] + [f"  {r['at'][5:16]}  {r.get('title', r.get('kind', ''))}" for r in al[-6:]]
    return "\n".join(out)


if __name__ == "__main__":
    print(main(int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 3))
