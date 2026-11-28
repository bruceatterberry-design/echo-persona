"""Self-optimisation, steps 7-9: TEST an improvement in isolation and COMPARE it with the existing implementation. The candidate runs as a separate process under
macOS sandbox-exec (no network except loopback when the experiment needs Echo's own Ollama, no reading Echo's data/config/memory/secrets, writes only to its own
folder, CPU/time/file-size limits). It sees only the cases the caller passes in. Production code is never touched. The verdict is a rule, not an opinion:
  better     median at least `min_gain` faster, on at least 70% of the cases individually, AND outputs agree on at least `min_agreement` of cases AND no more errors than baseline
  worse      slower, or outputs disagree, or more errors
  same       otherwise
Results are stored (table experiments) and summarised for a proposal's benchmark field."""
from __future__ import annotations

import json
import os
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

from . import audit, paths, store

store.SCHEMA += "CREATE TABLE IF NOT EXISTS experiments (id INTEGER PRIMARY KEY, created REAL NOT NULL, name TEXT NOT NULL, verdict TEXT NOT NULL, report TEXT NOT NULL);\n"


def profile(box, allow_localhost: bool) -> str:
    home = os.path.expanduser("~")
    deny = [str(paths.ROOT / "data"), str(paths.ROOT / "config"), str(paths.ROOT / "memory"), f"{home}/.ssh", f"{home}/.config", f"{home}/Library/Keychains", f"{home}/.claude", f"{home}/.aws", f"{home}/.gnupg"]
    net = '(deny network*)' + ('(allow network* (remote ip "localhost:*"))(allow network* (local ip "localhost:*"))' if allow_localhost else "")
    return (f'(version 1)(allow default)(deny file-read* {" ".join(f"(subpath {json.dumps(p)})" for p in deny)})(allow file-read* (subpath {json.dumps(str(box))}))'
            f'{net}(deny file-write* (require-not (require-any (subpath {json.dumps(str(box))}) (literal "/dev/null") (subpath "/dev/fd"))))')


def _limits():
    resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
    resource.setrlimit(resource.RLIMIT_FSIZE, (50_000_000, 50_000_000))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))


def _stats(ms: list[float]) -> dict:
    xs = sorted(ms)
    return {"n": len(xs), "p50": round(statistics.median(xs), 2), "p90": round(xs[min(len(xs) - 1, int(0.9 * (len(xs) - 1) + 0.5))], 2), "mean": round(statistics.fmean(xs), 2)} if xs else {"n": 0}


def verdict(base: dict, cand: dict, min_gain: float = 0.10, min_agreement: float = 1.0) -> dict:
    n = len(base["hash"])
    agree = sum(1 for a, b in zip(base["hash"], cand["hash"]) if a == b) / n if n else 0.0
    b50, c50 = statistics.median(base["ms"]), statistics.median(cand["ms"])
    gain = (b50 - c50) / b50 if b50 else 0.0
    # paired view: each case is timed under both versions, so compare case by case. "better" must be consistent, not one lucky median
    pg = [(b - c) / b for b, c in zip(base["ms"], cand["ms"]) if b > 0]
    faster = sum(1 for g in pg if g >= min_gain / 2) / len(pg) if pg else 0.0
    slower = sum(1 for g in pg if g <= -min_gain / 2) / len(pg) if pg else 0.0
    if cand["errors"] > base["errors"] or agree < min_agreement:
        v = "worse"
    elif gain >= min_gain and faster >= 0.7:
        v = "better"
    elif gain <= -min_gain and slower >= 0.7:
        v = "worse"
    else:
        v = "same"
    return {"verdict": v, "median_gain": round(gain, 3), "agreement": round(agree, 3), "consistency": {"cases_faster": round(faster, 2), "cases_slower": round(slower, 2)}, "baseline": _stats(base["ms"]) | {"errors": base["errors"]},
            "candidate": _stats(cand["ms"]) | {"errors": cand["errors"]}}


def run(name: str, baseline_src: str, candidate_src: str, cases: list, allow_localhost: bool = False, timeout: float = 120.0, min_gain: float = 0.10, min_agreement: float = 1.0) -> dict:
    """Both sources define run(case) -> JSON-able value. Returns the report (also stored)."""
    paths.ensure()
    box = paths.DATA / "sandbox" / f"{int(time.time())}-{''.join(c for c in name if c.isalnum())[:20]}"
    box.mkdir(parents=True, exist_ok=True)
    (box / "baseline.py").write_text(baseline_src)
    (box / "candidate.py").write_text(candidate_src)
    (box / "cases.json").write_text(json.dumps(cases))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(box), "TMPDIR": str(box), "LANG": "en_US.UTF-8"}
    t = time.time()
    try:
        p = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile(box, allow_localhost), sys.executable, "-I", str(Path(__file__).with_name("exp_runner.py")), str(box)],
                           capture_output=True, text=True, timeout=timeout, cwd=str(box), env=env, preexec_fn=_limits)
        raw = json.loads(p.stdout) if p.stdout.strip() else None
        if raw is None:
            rep = {"ok": False, "why": "experiment produced no result: " + (p.stderr.strip().splitlines() or ["?"])[-1][:200]}
        else:
            rep = {"ok": True} | verdict(raw["baseline"], raw["candidate"], min_gain, min_agreement) | {"cases": len(cases), "seconds": round(time.time() - t, 1)}
    except subprocess.TimeoutExpired:
        rep = {"ok": False, "why": f"timed out after {timeout:.0f} s"}
    except (ValueError, KeyError, OSError) as e:
        rep = {"ok": False, "why": f"experiment failed ({type(e).__name__})"}
    rep["name"], rep["sandbox"] = name, box.name
    with store.conn() as c:
        c.execute("INSERT INTO experiments (created, name, verdict, report) VALUES (?,?,?,?)", (time.time(), name[:80], rep.get("verdict", "failed"), json.dumps(rep)))
    audit.log("experiment", name=name[:60], verdict=rep.get("verdict", "failed"))
    return rep
