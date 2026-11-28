"""Orion Stage 1, offline check: does the predictor beat simple guesses on Echo's REAL recorded turns?

Reads the turn records in workspace.sqlite (read-only; intents and thread ids only, no words), in order, and for each turn
predicts BEFORE learning from it (prequential). Compares: bigram (core/feeling.py) vs unigram (ignores the previous message,
"always guess what is most common so far") vs uniform. Reports mean error (1 - P(actual)), mean log loss and top-1 accuracy.

    .venv/bin/python scripts/replay_feeling.py [db] [--json docs/bench/feeling-replay.json]
"""
import json, math, sqlite3, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import feeling as fl  # noqa: E402


def load(db: str):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = []
    for (rec,) in c.execute("SELECT record FROM turns ORDER BY started"):
        d = json.loads(rec).get("dialogue") or {}
        if d.get("intents") is not None and d.get("turn"):
            out.append((d["turn"], d["intents"], d.get("thread")))
    return out


def main():
    db = next((a for a in sys.argv[1:] if not a.startswith("--") and a.endswith(".sqlite")), str(ROOT / "data" / "workspace.sqlite"))
    turns = load(db)
    f, uni = fl.Feeling(), {k: 0.0 for k in fl.INTENTS}
    res = {"bigram": [], "unigram": [], "uniform": []}
    hit = {"bigram": 0, "unigram": 0, "uniform": 0}
    for turn, intents, thread in turns:
        actual = fl.dominant(intents)
        p = f.pred.predict(f.prev).intent
        tot = sum(uni.values()) + fl.ALPHA * len(fl.INTENTS)
        pu = {k: (uni[k] + fl.ALPHA) / tot for k in fl.INTENTS}
        for name, dist in (("bigram", p), ("unigram", pu), ("uniform", {k: 1 / len(fl.INTENTS) for k in fl.INTENTS})):
            res[name].append(1 - dist[actual])
            hit[name] += max(dist, key=dist.get) == actual if name != "uniform" else 0
        res.setdefault("logloss", {}).setdefault("bigram", []).append(-math.log(p[actual]))
        res["logloss"].setdefault("unigram", []).append(-math.log(pu[actual]))
        res["logloss"].setdefault("uniform", []).append(-math.log(1 / len(fl.INTENTS)))
        f.observe(turn, intents, thread)
        uni[actual] += 1
    n = len(turns)
    half = n // 2
    out = {"turns": n, "intent_counts": {k: int(v) for k, v in sorted(uni.items(), key=lambda kv: -kv[1]) if v}}
    for name in ("bigram", "unigram", "uniform"):
        e, ll = res[name], res["logloss"][name]
        out[name] = {"mean_error": round(sum(e) / n, 3), "mean_logloss": round(sum(ll) / n, 3),
                     "top1_acc": round(hit[name] / n, 3) if name != "uniform" else None,
                     "second_half_mean_error": round(sum(e[half:]) / max(1, n - half), 3),
                     "second_half_logloss": round(sum(ll[half:]) / max(1, n - half), 3)}
    out["verdict"] = ("bigram beats unigram" if out["bigram"]["mean_logloss"] < out["unigram"]["mean_logloss"]
                      else "bigram does NOT beat unigram")
    print(json.dumps(out, indent=1))
    if "--json" in sys.argv:
        Path(sys.argv[sys.argv.index("--json") + 1]).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
