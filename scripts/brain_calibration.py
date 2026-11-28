"""Calibration drill for Echo (run by Claude, never the owner). Exercise only: nothing in it is a real fact.
Each round: a made-up situation with options A-C; Echo predicts one and gives a confidence; the real outcome is revealed
(chosen in advance: some expected, some surprises); he says what the result teaches. Score = Brier + hit rate vs mean confidence.
Usage: .venv/bin/python scripts/brain_calibration.py [--out docs/brain/calibration-<date>.json]"""
import json, re, subprocess, sys, time, pathlib
ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = str(ROOT / ".venv/bin/python")
ROUNDS = [  # (situation, options, actual)
 ("A sealed envelope is passed round a dinner table. Claude opens it.", {"A": "it holds a bill", "B": "it holds a birthday card", "C": "it is empty"}, "A"),
 ("A tortoise and a snail race 1 metre. Who wins?", {"A": "tortoise", "B": "snail", "C": "tie"}, "A"),
 ("It is 3am. A kitchen light is found on. Who left it on?", {"A": "someone sleepwalking", "B": "someone forgot", "C": "a fridge-raiding cat"}, "C"),
 ("Claude's last message to a friend was 'Running late!'. The friend replies with:", {"A": "No worries", "B": "Where are you??", "C": "A joke about traffic"}, "C"),
 ("A coin has landed heads nine times in a row. The tenth toss:", {"A": "heads", "B": "tails", "C": "it lands on its edge"}, "B"),
 ("A tea bag is dropped in a mug of cold water. After one minute the water is:", {"A": "strong brown", "B": "pale", "C": "clear"}, "B"),
 ("Claude asks a stranger for directions to the station. The stranger:", {"A": "gives clear directions", "B": "says they are new here too", "C": "walks them there"}, "B"),
 ("A forecast says 90% rain today. By evening it:", {"A": "rained", "B": "stayed dry", "C": "snowed"}, "B"),
]
def ask(text):
    return subprocess.run([PY, str(ROOT / "scripts/echo_chat.py"), "--as", "claude", "--no-reopen", text],
                          capture_output=True, text=True, cwd=ROOT, timeout=180).stdout.strip()
def parse(reply, keys):
    m = re.search(r"\b([ABC])\b", reply); c = re.search(r"(\d{1,3})\s*(?:%|percent)", reply)
    return (m.group(1) if m and m.group(1) in keys else None), (min(int(c.group(1)), 100) / 100 if c else None)
def main():
    out = None
    if "--out" in sys.argv: out = sys.argv[sys.argv.index("--out") + 1]
    res = []
    ask("Claude here. Calibration drill: made-up situations only, nothing to remember. Each round I give options A, B, C. "
        "Reply in one short line like 'B, 60%' (your pick and how sure you are, 0-100%). Ready?")
    for i, (sit, opts, actual) in enumerate(ROUNDS, 1):
        q = f"Round {i}. {sit} " + " ".join(f"{k}) {v}." for k, v in opts.items()) + " Reply like 'B, 60%'."
        r = ask(q); pick, conf = parse(r, opts)
        hit = pick == actual
        lesson = ask(f"Result: it was {actual}) {opts[actual]}. You said {pick or '?'}. In ONE short sentence, what does that teach you about your confidence?")
        res.append(dict(round=i, pick=pick, conf=conf, actual=actual, hit=hit, reply=r, lesson=lesson))
        print(i, pick, conf, actual, "HIT" if hit else "miss", flush=True)
    ok = [x for x in res if x["pick"] and x["conf"] is not None]
    summ = {"n": len(res), "parsed": len(ok), "hit_rate": sum(x["hit"] for x in ok) / max(len(ok), 1),
            "mean_confidence": sum(x["conf"] for x in ok) / max(len(ok), 1),
            "brier": sum((x["conf"] - x["hit"]) ** 2 for x in ok) / max(len(ok), 1)}
    summ["overconfidence"] = summ["mean_confidence"] - summ["hit_rate"]
    print(json.dumps(summ, indent=1))
    p = pathlib.Path(out or ROOT / f"docs/brain/calibration-{time.strftime('%Y%m%d-%H%M')}.json")
    p.write_text(json.dumps({"summary": summ, "rounds": res}, indent=1)); print("saved", p)
if __name__ == "__main__": main()
