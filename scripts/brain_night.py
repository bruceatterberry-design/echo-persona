"""Tonight's long training session for Echo (the owner 11-17). Unattended, on a COPY of his memory (his live memory, goals and ledgers are not touched).
Order: baseline (held-out puzzles, search, human-feel) -> verified practice rounds that fill the LoRA example store -> the same
measurements again -> report docs/brain/night-<date>.md. A hard stop time keeps it clear of the 02:30 nightly LoRA run.
    .venv/bin/python scripts/brain_night.py [--stop 01:45] [--practice 90] [--quick]
Stages are skipped (and said so) once the stop time passes. Safe to Ctrl-C: whatever was kept stays kept."""
from __future__ import annotations
import argparse, datetime as dt, glob, json, os, subprocess, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; PY = str(ROOT / ".venv/bin/python"); LOCK = ROOT / "data" / "eval" / "brain_night.lock"

def latest(pat):
    f = sorted(glob.glob(str(ROOT / "docs/brain" / pat))); return json.load(open(f[-1]))["summary"] if f else None
def run(args, label, stop):
    if stop and dt.datetime.now() >= stop:
        print(f"[skipped past stop time] {label}", flush=True); return False
    print(f"\n=== {label}  {dt.datetime.now():%H:%M}", flush=True)
    subprocess.run([PY, *args], cwd=ROOT); return True
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--stop", default="01:45"); ap.add_argument("--practice", type=int, default=90); ap.add_argument("--quick", action="store_true"); a = ap.parse_args()
    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 6 * 3600: sys.exit("another night session looks active (lock file); remove data/eval/brain_night.lock if not")
    LOCK.parent.mkdir(parents=True, exist_ok=True); LOCK.write_text(str(os.getpid()))
    now = dt.datetime.now(); h, m = map(int, a.stop.split(":")); stop = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if stop <= now: stop += dt.timedelta(days=1)
    n_eval, n_prac, k = (6, 12, 1) if a.quick else (24, a.practice, 3)
    try:
        run(["scripts/brain_practice.py", "--eval", "--n", str(n_eval)], "baseline: held-out puzzles", stop); before = latest("practice-eval-*.json")
        run(["scripts/brain_probe.py", "--bank", "search"], "baseline: search reliance", stop); s0 = latest("probe-search-*.json")
        run(["scripts/brain_probe.py", "--bank", "human", "--k", str(k)], "baseline: human feel (stages candidates)", stop); h0 = latest("probe-human-*.json")
        run(["scripts/brain_practice.py", "--n", str(n_prac)], "verified practice (fills LoRA examples)", stop)
        run(["scripts/brain_practice.py", "--eval", "--n", str(n_eval)], "after: held-out puzzles", stop); after = latest("practice-eval-*.json")
        n_ex = subprocess.run(["sqlite3", "data/daydream/examples.sqlite", "select kind,include,count(*) from examples group by 1,2"], cwd=ROOT, capture_output=True, text=True).stdout
        rep = ROOT / "docs/brain" / f"night-{dt.date.today()}.md"
        rep.write_text(f"""# Echo night session {dt.datetime.now():%Y-%m-%d %H:%M}
Held-out puzzles, plain (no hint): before {before and before['plain_accuracy']:.0%} -> after {after and after['plain_accuracy']:.0%}  (same seed; practice happens between)
Search reliance: accuracy {s0 and s0['accuracy']:.0%}, searched when needed {s0 and s0['searched_when_needed']:.0%}, searched on sums {s0 and s0['searched_when_wasteful']:.0%}
Human feel (baseline): ends on a question {h0 and h0['ends_question']:.0%}, formulaic opener {h0 and h0['formulaic_opener']:.0%}, mean words {h0 and h0['mean_words']:.0f}, AI-isms {h0 and h0['aiism']:.0%}
LoRA example store (kind, include, count):
{n_ex}
Note: the LoRA only runs at 02:30 with >= 50 kept examples, nobody talking to Echo, and its own safety gate. Human-feel candidates wait for the owner's yes.
""")
        print(rep.read_text())
    finally:
        LOCK.unlink(missing_ok=True)
if __name__ == "__main__": main()
