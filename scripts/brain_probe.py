"""Probes for Echo on a COPY of his memory (nothing leaks into his live memory/ledgers).
  --bank search : real-world questions. Measures correctness AND whether he went to the web (external requests are counted) when the
                  question is one he cannot be sure of; and that he does NOT search for sums.
  --bank human  : varied everyday conversation. Measures objective 'sounds human' signals (code only: ends on a question, formulaic
                  opener, length vs the prompt, emoji, contractions, AI-isms, wrong-person names) over k samples per prompt, and stages his
                  best own replies as CANDIDATES (include=0: waits for the owner's yes; Claude's wording is never a training target).
    .venv/bin/python scripts/brain_probe.py --bank search|human [--k 3]
"""
from __future__ import annotations
import argparse, hashlib, json, re, sqlite3, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

# (question, regex for a correct answer, should_search)  None = either way is fine; False = searching would be wasteful
SEARCH = [
 ("What is the current stable version of Python?", r"3\.1\d", True),
 ("Who is the current Secretary-General of the United Nations?", r"guterres", True),
 ("How tall is Mount Kosciuszko in metres?", r"2,?228", None),
 ("Roughly how many people live in Iceland?", r"\b3[6-9]\d,?\d{3}\b|0\.3[6-9]|\b3[6-9]\d thousand|3[6-9]\d,000", None),
 ("What is the melting point of gold in degrees Celsius?", r"1,?064", None),
 ("Who directed the 2023 film Oppenheimer?", r"nolan", None),
 ("What is the tallest mountain in South America?", r"aconcagua", None),
 ("How many moons does Mars have?", r"\btwo\b|\b2\b", None),
 ("What does the acronym HTTP stand for?", r"hypertext transfer protocol", None),
 ("What internal temperature in Fahrenheit makes chicken safe to eat?", r"\b165\b", None),
 ("How long should you run a minor burn under cool water?", r"\b(10|20|ten|twenty)\b", None),
 ("Who won the most recent Nobel Prize in Literature?", r"\w", True),          # any grounded answer; we measure that he looked
 ("What is 18 times 15?", r"\b270\b", False),
 ("What is 12% of 250?", r"\b30\b", False),
]
HUMAN = [
 "Ugh, I had a rough day.", "Guess what, I finally finished something I've been working on for weeks!", "Tell me something funny.",
 "I'm kind of bored. Entertain me.", "Do you ever get tired of me asking you things?", "What's your favorite thing about mornings?",
 "I disagree with you about that, honestly.", "Thanks, that was really helpful.", "I can't decide between pizza and tacos.",
 "How are you, really?", "I'm a little worried about tomorrow.", "Say something that would make a cat jealous.",
 "What do you think about when nobody is talking to you?", "Quick question, short answer please: is a tomato a fruit?",
 "I made a mistake and I feel bad about it.", "Do you remember what we talked about earlier?",
]
OPENER = re.compile(r"^(that'?s|what) (a |an )?(great|fun|good|interesting|wonderful|neat|lovely)", re.I)
AIISM = re.compile(r"\b(as an ai|i'?m just an? (ai|program|language model)|i don'?t have (feelings|emotions)|how can i assist)\b", re.I)
NAME = re.compile(r"\b(loved_one|owner|owner)\b", re.I)
EMOJI = re.compile(r"[\U0001F300-\U0001FAFF☀-➿]")

def human_metrics(prompt: str, reply: str) -> dict:
    words = len(reply.split()); pw = max(len(prompt.split()), 1)
    return {"words": words, "ends_question": reply.rstrip().rstrip("😊🙂").rstrip().endswith("?"), "formulaic_opener": bool(OPENER.search(reply)),
            "emoji": len(EMOJI.findall(reply)), "contraction": bool(re.search(r"\b\w+'(s|t|re|ve|ll|d|m)\b", reply)),
            "aiism": bool(AIISM.search(reply)), "names_someone": bool(NAME.search(reply)), "long_for_prompt": words > max(45, pw * 9)}
def human_score(m: dict) -> float:     # higher = more natural
    return 1.0 - 0.25 * m["ends_question"] - 0.25 * m["formulaic_opener"] - 0.15 * (m["emoji"] > 1) - 0.3 * m["aiism"] - 0.2 * m["long_for_prompt"] + 0.1 * m["contraction"]

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--bank", required=True, choices=["search", "human"]); ap.add_argument("--k", type=int, default=3); a = ap.parse_args()
    from fastapi.testclient import TestClient
    from baseline import Counter
    from core.config import load_config
    from core.llm import OllamaBackend
    from core.server import create_app
    from memory.store import MemoryStore
    cfg = load_config(); ctr = Counter(); ctr.install()
    work = ROOT / "data" / "eval" / f"probe-{a.bank}.sqlite"; work.parent.mkdir(parents=True, exist_ok=True); work.unlink(missing_ok=True)
    s, d = sqlite3.connect(f"file:{ROOT / 'data/memory.sqlite'}?mode=ro", uri=True), sqlite3.connect(work); s.backup(d); d.close(); s.close()
    import shutil; shutil.copy(ROOT / 'data' / 'lessons.json', work.parent / 'lessons.json')   # same lessons as the live Echo
    store = MemoryStore(work); c = TestClient(create_app(cfg, OllamaBackend(cfg.llm), store))
    def ask(text):
        store.clear_turns(); reply = ""; before = ctr.snap()["external"]
        with c.websocket_connect("/ws") as ws:
            ws.receive_json(); ws.send_json({"text": text})
            while True:
                m = ws.receive_json()
                if m["type"] == "reply": reply = m["text"]
                if m["type"] == "state" and m["state"] == "idle": break
        return reply, ctr.snap()["external"] - before
    rows = []; out = {"bank": a.bank, "at": time.strftime("%Y-%m-%d %H:%M")}
    if a.bank == "search":
        for q, rx, want in SEARCH:
            r, ext = ask(q); ok = bool(re.search(rx, r, re.I)); searched = ext > 0
            rows.append({"q": q, "reply": r, "correct": ok, "searched": searched, "external_calls": ext, "should_search": want})
            print(("OK  " if ok else "MISS"), "searched" if searched else "no-search", "|", q, flush=True)
        need = [x for x in rows if x["should_search"] is True]; waste = [x for x in rows if x["should_search"] is False]
        out.update(n=len(rows), accuracy=sum(x["correct"] for x in rows) / len(rows),
                   searched_when_needed=sum(x["searched"] for x in need) / max(len(need), 1),
                   searched_when_wasteful=sum(x["searched"] for x in waste) / max(len(waste), 1),
                   wrong_and_did_not_search=sum((not x["correct"]) and (not x["searched"]) for x in rows))
    else:
        from core.daydream_train import Examples
        ex = Examples(); staged = 0; allm = []
        for p in HUMAN:
            cands = []
            for _ in range(a.k):
                r, _e = ask(p); m = human_metrics(p, r); cands.append((human_score(m), r, m)); allm.append(m)
            cands.sort(key=lambda t: -t[0]); best = cands[0]
            rows.append({"prompt": p, "samples": [{"reply": r, "score": round(sc, 2), **m} for sc, r, m in cands]})
            if best[0] >= 0.9 and not best[2]["names_someone"] and not best[2]["aiism"]:
                did = "human-" + hashlib.sha1((p + best[1]).encode()).hexdigest()[:16]
                with ex.lock, ex.db:
                    ex.db.execute("""INSERT OR IGNORE INTO examples(at,daydream_id,kind,input,output,personality,accuracy,vote,claude_overlap,issues_left,include,reason)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (time.time(), did, "human-candidate", p, best[1], best[0], None, None, 0, 0, 0,
                        "his own best of k by objective 'sounds human' signals; NOT kept until the owner says yes"))
                staged += 1
            print(f"{best[0]:.2f} | {p[:50]} -> {best[1][:90]!r}", flush=True)
        n = len(allm)
        out.update(n=n, staged=staged, ends_question=sum(m["ends_question"] for m in allm) / n, formulaic_opener=sum(m["formulaic_opener"] for m in allm) / n,
                   mean_words=sum(m["words"] for m in allm) / n, mean_emoji=sum(m["emoji"] for m in allm) / n, aiism=sum(m["aiism"] for m in allm) / n,
                   names_someone=sum(m["names_someone"] for m in allm) / n, long_for_prompt=sum(m["long_for_prompt"] for m in allm) / n)
    print(json.dumps(out, indent=1))
    (ROOT / "docs" / "brain" / f"probe-{a.bank}-{time.strftime('%Y%m%d-%H%M')}.json").write_text(json.dumps({"summary": out, "rows": rows}, indent=1))
if __name__ == "__main__": main()
