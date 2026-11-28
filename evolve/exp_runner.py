"""Runs INSIDE the experiment sandbox (python -I, no network except loopback when allowed, may write only its own folder, cannot read Echo's data/config/memory).
Loads baseline.py and candidate.py from its folder, runs every case through both (alternating which goes first), and prints timings and a hash of each output."""
import hashlib
import importlib.util
import json
import sys
import time


def load(d, name):
    spec = importlib.util.spec_from_file_location(name, f"{d}/{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    d = sys.argv[1]
    cases = json.load(open(f"{d}/cases.json"))
    mods = {"baseline": load(d, "baseline"), "candidate": load(d, "candidate")}
    res = {k: {"ms": [], "hash": [], "errors": 0} for k in mods}
    for i, c in enumerate(cases):
        order = ("baseline", "candidate") if i % 2 == 0 else ("candidate", "baseline")
        for k in order:
            t = time.perf_counter()
            try:
                out = mods[k].run(c)
                h = hashlib.sha256(json.dumps(out, sort_keys=True, default=str).encode()).hexdigest()[:16]
            except Exception as e:  # noqa: BLE001
                res[k]["errors"] += 1
                h = "error:" + type(e).__name__
            res[k]["ms"].append(round((time.perf_counter() - t) * 1000, 3))
            res[k]["hash"].append(h)
    sys.stdout.write(json.dumps(res))


main()
