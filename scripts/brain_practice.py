"""Verified self-practice for Echo's LoRA (the owner 11-17: "make sure as he begins to grow LoRA adaptations take place").

Why this shape: his training rules forbid Claude's wording in training data, and a chat lesson does not stick (counting stayed wrong
after a lesson). So CODE makes the puzzles and knows the answers; Echo answers in his own words, through the real reply pipeline on a
COPY of his memory (nothing leaks into his live memory, goals or ledgers). Each puzzle is asked with a short habit hint (spell it out,
write the ranking line, work in parts). Only answers that are CORRECT and show the habit are kept, and they are saved against the
PLAIN question (no hint), so the nightly LoRA (scripts/daydream_train.py, 02:30, safety gate, undo) teaches him to use the habit
unprompted. Wrong answers are never kept. Held-out puzzles (--eval, other seed) measure progress and are never trained on.

    .venv/bin/python scripts/brain_practice.py --n 20            # make + keep up to 20 verified examples
    .venv/bin/python scripts/brain_practice.py --eval --n 12     # score only (held-out seed), saves nothing to the training store
"""
from __future__ import annotations
import argparse, hashlib, json, random, re, sqlite3, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NAMES = ["Ann", "Bo", "Cy", "Dee", "Eli", "Fay", "Gus", "Hal", "Ivy", "Jon", "Kai", "Lin", "Max", "Nia", "Oz", "Pam", "Quinn", "Ray", "Sue", "Tim", "Uma", "Vic", "Wes", "Zed"]
WORDS = ["possesses", "weekend", "cheeseburger", "bookkeeper", "committee", "Mississippi", "banana", "strawberry", "assessment", "occurrence",
         "balloon", "coffee", "successful", "necessary", "parallel", "tomorrow", "address", "millennium", "beginning", "pepper", "raspberry",
         "mathematics", "passenger", "vacuum", "accommodate", "rhythm", "sweetheart", "bubblegum", "tennessee", "hippopotamus"]
NUMW = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve"}

EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
# never kept as training text: family names, invented checks, memory-lookup refusals
BANNED = re.compile(r"\b(loved_one|owner|owner|lean 4|verified|my notes|my memories|i don'?t have any notes)\b", re.I)

def statements(t: str) -> list[str]:
    """Sentences that are not questions (he usually ends with a follow-up question or offer), emoji removed."""
    t = EMOJI.sub("", t).strip()
    return [p for p in re.split(r"(?<=[.!?])\s+", t) if p.strip() and not p.rstrip().endswith("?")]

def last_sentence(t: str) -> str:
    st = statements(t)
    return st[-1] if st else t

def gen_order(r):
    n = r.choice([3, 4, 5]); ppl = r.sample(NAMES, n)            # ppl[0] is highest
    adj, big = ("older", "younger") if r.random() < .5 else ("taller", "shorter")
    facts = []
    for a, b in zip(ppl, ppl[1:]):
        facts.append(f"{a} is {adj} than {b}." if r.random() < .6 else f"{b} is {big} than {a}.")
    r.shuffle(facts)
    k = r.randint(2, n - 1) if n > 2 else 1
    sup = "oldest" if adj == "older" else "tallest"
    ords = {2: "second", 3: "third", 4: "fourth"}
    q = " ".join(facts) + f" Who is the {ords[k]} {sup}?"
    hint = " (Habit: first write the full ranking in one line like 'A > B > C', number it, read the position off that line, then finish with one plain sentence naming the person.)"
    def check(reply):
        st = statements(reply); pick = [x for x in st if re.search(r"\b(second|third|fourth|middle)\b", x, re.I)]
        ls = (pick or st[-1:] or [reply])[-1]
        others = [x for x in ppl if x != ppl[k - 1] and re.search(rf"\b{x}\b", ls)]
        return bool(re.search(rf"\b{ppl[k-1]}\b", ls)) and not others
    def habit(reply):
        return bool(re.search(r">", reply)) and not BANNED.search(reply)
    return "order", q, hint, check, habit

def gen_count(r):
    w = r.choice(WORDS); letter = r.choice(sorted(set(w.lower()), key=lambda c: -w.lower().count(c))[:3]); n = w.lower().count(letter)
    q = f"How many times does the letter {letter} appear in the word '{w}'?"
    hint = " (Habit: spell the word letter by letter with a number after each letter, list where the letter is, count them, then finish with one plain sentence giving the number.)"
    def check(reply):
        sts = [x for x in statements(reply) if re.search(rf"\b{letter}\b|'{letter}'|letter", x, re.I) and re.search(r"appear|times|has|there|total|count|{0}".format(letter), x, re.I)] or statements(reply)[-1:]
        ls = " ".join(sts).lower()
        nums = re.findall(r"\b\d+\b", ls) + [v for v, k in NUMW.items() if re.search(rf"\b{k}\b", ls)]
        return n in [int(x) for x in nums]
    def habit(reply):
        return len(re.findall(r"[A-Za-z]\W{0,3}\d{1,2}\b|\b\d{1,2}\W{0,3}[A-Za-z]\b", reply)) >= max(4, len(w) // 2) and not BANNED.search(reply)
    return "count", q, hint, check, habit

def gen_math(r):
    if r.random() < .6:
        a, b = r.randint(12, 49), r.randint(11, 29); ans = a * b; q = f"What is {a} times {b}?"
    else:
        p, v = r.choice([10, 15, 20, 25, 30, 40]), r.choice([60, 80, 120, 160, 240, 360, 480]); ans = round(p * v / 100); q = f"What is {p}% of {v}?"
    hint = " (Habit: work it in small parts and add them up, then finish with one plain sentence giving the result.)"
    return "math", q, hint, (lambda reply: str(ans) in " ".join(statements(reply)).replace(",", "")), (lambda reply: not BANNED.search(reply))

GENS = [gen_order, gen_count, gen_math]

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--n", type=int, default=10); ap.add_argument("--eval", action="store_true")
    ap.add_argument("--attempts", type=int, default=3); ap.add_argument("--seed", type=int, default=None); a = ap.parse_args()
    seed = a.seed if a.seed is not None else (999 if a.eval else int(time.time()) % 100000 + 1000)
    r = random.Random(seed)
    import httpx  # noqa: F401
    from fastapi.testclient import TestClient
    from core.config import load_config
    from core.llm import OllamaBackend
    from core.server import create_app
    from memory.store import MemoryStore
    cfg = load_config()
    work = ROOT / "data" / "eval" / "practice.sqlite"; work.parent.mkdir(parents=True, exist_ok=True); work.unlink(missing_ok=True)
    s, d = sqlite3.connect(f"file:{ROOT / 'data/memory.sqlite'}?mode=ro", uri=True), sqlite3.connect(work); s.backup(d); d.close(); s.close()
    import shutil; shutil.copy(ROOT / 'data' / 'lessons.json', work.parent / 'lessons.json')   # same lessons as the live Echo
    store = MemoryStore(work); c = TestClient(create_app(cfg, OllamaBackend(cfg.llm), store))
    ex = None
    if not a.eval:
        from core.daydream_train import Examples
        ex = Examples()
    def ask(text):
        store.clear_turns(); reply = ""
        with c.websocket_connect("/ws") as ws:
            ws.receive_json(); ws.send_json({"text": text})
            while True:
                m = ws.receive_json()
                if m["type"] == "reply": reply = m["text"]
                if m["type"] == "state" and m["state"] == "idle": break
        return reply
    tally = {}; kept = 0; log = []
    for i in range(a.n):
        kind, q, hint, check, habit = r.choice(GENS)(r)
        t = tally.setdefault(kind, {"asked": 0, "plain_ok": 0, "hinted_ok": 0, "kept": 0}); t["asked"] += 1
        plain = ask(q); pok = bool(check(plain)); t["plain_ok"] += pok     # how he does with NO hint = the real measure
        row = {"kind": kind, "q": q, "plain": plain, "plain_ok": pok}
        if not a.eval and not pok:
            for _ in range(a.attempts):
                h = ask(q + hint)
                if check(h) and habit(h):
                    t["hinted_ok"] += 1
                    did = "practice-" + hashlib.sha1((q + h).encode()).hexdigest()[:16]
                    with ex.lock, ex.db:
                        ex.db.execute("""INSERT OR IGNORE INTO examples(at,daydream_id,kind,input,output,personality,accuracy,vote,claude_overlap,
                            issues_left,include,reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (time.time(), did, "practice", q, h, None, 1.0, None, 0, 0, 1,
                            "verified by code against the computed answer; habit shown; asked with a hint, kept against the plain question"))
                    t["kept"] += 1; kept += 1; row["kept_reply"] = h; break
        elif not a.eval and pok and habit(plain):   # he already did it right with no hint: keep that too (it reinforces the habit)
            did = "practice-" + hashlib.sha1((q + plain).encode()).hexdigest()[:16]
            with ex.lock, ex.db:
                ex.db.execute("""INSERT OR IGNORE INTO examples(at,daydream_id,kind,input,output,personality,accuracy,vote,claude_overlap,issues_left,include,reason)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (time.time(), did, "practice", q, plain, None, 1.0, None, 0, 0, 1,
                    "verified by code against the computed answer; correct with no hint"))
            t["kept"] += 1; kept += 1
        log.append(row); print(f"[{kind}] plain {'OK ' if pok else 'MISS'} kept={kept} | {q[:70]}", flush=True)
    asked = sum(v["asked"] for v in tally.values()); pok = sum(v["plain_ok"] for v in tally.values())
    out = {"seed": seed, "eval": a.eval, "asked": asked, "plain_accuracy": pok / max(asked, 1), "by_kind": tally, "kept_total": kept}
    print(json.dumps(out, indent=1))
    p = ROOT / "docs" / "brain" / f"practice-{'eval' if a.eval else 'train'}-{time.strftime('%Y%m%d-%H%M')}.json"
    p.write_text(json.dumps({"summary": out, "rows": log}, indent=1)); print("saved", p)
if __name__ == "__main__": main()
