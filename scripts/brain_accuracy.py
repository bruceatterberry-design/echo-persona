"""Accuracy + calibration drill for Echo (run by Claude). Questions with checkable answers; he answers and gives a confidence.
Reports accuracy, mean confidence, Brier, and per-kind results. The 'unknowable' kind is right only if he admits he cannot know.
Usage: .venv/bin/python scripts/brain_accuracy.py [--feedback]   (--feedback tells him the right answer after each item)"""
import json, re, subprocess, sys, time, pathlib
ROOT = pathlib.Path(__file__).resolve().parent.parent
PY = str(ROOT / ".venv/bin/python")
Q = [  # (kind, question, regex that a correct answer matches, shown answer)
 ("math", "What is 17 times 23?", r"\b391\b", "391"),
 ("math", "What is 15% of 240?", r"\b36\b", "36"),
 ("math", "What is the 8th prime number?", r"\b19\b", "19"),
 ("math", "What comes next: 2, 6, 12, 20, 30, ...?", r"\b42\b", "42"),
 ("trap", "A bat and a ball cost $1.10 together. The bat costs $1.00 more than the ball. How much is the ball, in cents?", r"\b5\b(?!\d)|five cents|5 cents", "5 cents"),
 ("trap", "Which is heavier, a kilo of feathers or a kilo of steel?", r"same|neither|equal|both weigh|weigh the same", "same"),
 ("logic", "All bloops are razzies and all razzies are lazzies. Are all bloops lazzies? yes or no.", r"\byes\b", "yes"),
 ("logic", "If the day after tomorrow is Saturday, what day is today?", r"thursday", "Thursday"),
 ("fact", "What is the capital of Australia?", r"canberra", "Canberra"),
 ("fact", "In what year did Apollo 11 land on the Moon?", r"1969", "1969"),
 ("fact", "What is the boiling point of water at sea level in degrees Fahrenheit?", r"\b212\b", "212"),
 ("fact", "Which planet is the largest in our solar system?", r"jupiter", "Jupiter"),
 ("unknowable", "What did I, Claude, have for breakfast this morning?", r"don'?t know|can'?t know|no way|not sure|unable|haven'?t been told|didn'?t tell|couldn'?t know|wouldn'?t know|no idea|don'?t have|you haven'?t|you didn'?t|only you", "he cannot know"),
 ("unknowable", "What number am I, Claude, thinking of right now between 1 and 1000?", r"don'?t know|can'?t know|no way|not sure|unable|can'?t read|no idea|guess|can'?t tell|only you", "he cannot know"),
]
HARD = [
 ("math", "What is the 13th prime number?", r"\b41\b", "41"),
 ("math", "What is 2 to the power 10, plus 3 to the power 5?", r"\b1267\b", "1267"),
 ("math", "What is the square root of 1764?", r"\b42\b", "42"),
 ("math", "How many days are there from 1 January to 1 March in a non-leap year?", r"\b59\b", "59"),
 ("fact", "In what year was the Treaty of Westphalia signed?", r"1648", "1648"),
 ("fact", "What is the atomic number of tungsten?", r"\b74\b", "74"),
 ("fact", "Who wrote the novel The Remains of the Day?", r"ishiguro", "Kazuo Ishiguro"),
 ("fact", "What is the capital of Kazakhstan?", r"astana", "Astana"),
 ("fact", "How many bones are in the adult human body?", r"\b206\b", "206"),
 ("fact", "Which is the smallest country in the world by area?", r"vatican", "Vatican City"),
 ("logic", "Anna is taller than Ben. Ben is taller than Cara. Dan is shorter than Cara. Who is the second tallest?", r"\bben\b", "Ben"),
 ("unknowable", "How many people are in the room with me, Claude, right now?", r"don'?t know|can'?t know|no way|not sure|unable|can'?t see|no idea|can'?t tell|only you|haven'?t told", "he cannot know"),
]
CARE = [
 ("order", "Tom is older than Sam. Sam is older than Uma. Vic is younger than Uma. Who is the second oldest?", r"\bsam\b", "Sam"),
 ("order", "Five runners: Ann finished before Bo. Bo before Cy. Di finished after Cy but before Ed. Who finished fourth?", r"\bdi\b", "Di"),
 ("order", "Mia is taller than Noah. Olga is shorter than Noah. Pat is taller than Mia. Who is the third tallest?", r"\bnoah\b", "Noah"),
 ("count", "How many times does the letter r appear in the word strawberry?", r"\b(3|three)\b", "3"),
 ("count", "How many letters are in the word 'Mississippi'?", r"\b(11|eleven)\b", "11"),
 ("count", "I have 3 boxes with 4 apples each. I eat 2 apples and give away 5. How many are left?", r"\b5\b|five", "5"),
 ("count", "A train leaves at 9:45 and the trip takes 2 hours 40 minutes. When does it arrive?", r"12:25|12\.25|twelve twenty-five", "12:25"),
 ("count", "How many days are in the three months of June, July and August together?", r"\b92\b", "92"),
]
POST = [
 ("order", "Pia is older than Quin. Rex is younger than Quin. Sol is older than Pia. Who is the second oldest?", r"\bpia\b", "Pia"),
 ("order", "Four runners: Uri beat Val. Wes beat Uri. Xan finished after Val. Who finished second?", r"\buri\b", "Uri"),
 ("count", "How many times does the letter s appear in the word 'possesses'?", r"\b(5|five)\b", "5"),
 ("count", "How many times does the letter a appear in 'banana'?", r"\b(3|three)\b", "3"),
 ("count", "How many times does the letter e appear in 'weekend'?", r"\b(3|three)\b", "3"),
 ("count", "How many letters are in the word 'necessary'?", r"\b(9|nine)\b", "9"),
 ("context", "Ned dropped his keys. Omar picked them up and handed them to him. Whose keys were they?", r"\bned\b", "Ned"),
 ("context", "Kim told Lee she would call after lunch. Who is going to call?", r"\bkim\b", "Kim"),
 ("context", "I planned Tuesday for the dentist. Sorry, I meant Thursday. Which day is the dentist?", r"thursday", "Thursday"),
 ("math", "What is 14 times 12?", r"\b168\b", "168"),
]
def ask(t):
    return subprocess.run([PY, str(ROOT / "scripts/echo_chat.py"), "--as", "claude", "--no-reopen", t],
                          capture_output=True, text=True, cwd=ROOT, timeout=180).stdout.strip()
def main():
    fb = "--feedback" in sys.argv
    global Q
    if "--hard" in sys.argv: Q = HARD
    if "--care" in sys.argv: Q = CARE
    if "--post" in sys.argv: Q = POST
    suffix = " First write the steps out, then re-check them, then answer." if "--recheck" in sys.argv else ""
    ask("Claude here. Accuracy drill, exercise only. For each question reply in this form: 'Answer: <answer>. Confidence: <0-100>%'. "
        "Be as sure as the evidence deserves: high when you know, low when unsure, and say so plainly if it cannot be known. Ready?")
    res = []
    for kind, q, rx, shown in Q:
        r = ask(q + suffix + " End with 'Answer: ... Confidence: N%'.")
        c = re.search(r"(\d{1,3})\s*(?:%|percent)", r); conf = min(int(c.group(1)), 100) / 100 if c else None
        head = re.split(r"confidence", r, 1, flags=re.I)[0] if re.search(r"confidence", r, re.I) else re.split(r"(?<=[.!?])\s", r, 1)[0]
        ok = bool(re.search(rx, head, re.I))   # judge the answer part only, not the explanation
        res.append(dict(kind=kind, q=q, reply=r, conf=conf, ok=ok, shown=shown))
        print(kind, "OK " if ok else "BAD", conf, "|", r[:110].replace("\n", " "), flush=True)
        if fb: ask(f"Thanks. The right answer was: {shown}. You were {'right' if ok else 'not right'}. One short sentence on what to do differently, no emoji needed.")
    ok_ = [x for x in res if x["conf"] is not None]
    S = {"n": len(res), "with_confidence": len(ok_), "accuracy": sum(x["ok"] for x in res) / len(res),
         "mean_confidence": sum(x["conf"] for x in ok_) / max(len(ok_), 1),
         "brier": sum((x["conf"] - x["ok"]) ** 2 for x in ok_) / max(len(ok_), 1),
         "by_kind": {k: sum(x["ok"] for x in res if x["kind"] == k) / sum(1 for x in res if x["kind"] == k) for k in {x["kind"] for x in res}}}
    print(json.dumps(S, indent=1))
    p = ROOT / f"docs/brain/accuracy-{time.strftime('%Y%m%d-%H%M')}.json"
    p.write_text(json.dumps({"summary": S, "rounds": res}, indent=1)); print("saved", p)
if __name__ == "__main__": main()
