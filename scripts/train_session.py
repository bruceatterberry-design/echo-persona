#!/usr/bin/env python3
"""Echo training session harness (2026-11-24, the owner's 60-minute directive).

Runs exercises through Echo's REAL reply pipeline on an isolated, synthetic memory (no private data in, none out; production code, memory, config and models are not touched).
Method per exercise family: ATTEMPT -> score -> (if wrong) FEEDBACK that teaches the method but not the new answer -> a SIMILAR problem in the same conversation
(`after_feedback`) AND the same similar problem in a fresh conversation (`control`). In-context gains are measured against the control: they are NOT persistent learning.
Open-ended answers are scored by a rubric judge on the tower (a small model: read as a hint). Everything is saved as JSON plus reusable examples.

    .venv/bin/python scripts/train_session.py OUT_DIR [--phase reasoning,memory,conversation,curiosity,self]
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from core.config import load_config  # noqa: E402
from core.llm import OllamaBackend  # noqa: E402
from core.repeats import evaluate  # noqa: E402
from core.server import create_app  # noqa: E402
from eval_phase1 import ask  # noqa: E402
from memory.store import Memory, MemoryStore  # noqa: E402

JUDGE_HOST, JUDGE_MODEL = "http://192.168.0.10:11434", "qwen3.5:9b"
T0 = time.time()
LOG: list[dict] = []


def num(reply: str):
    xs = re.findall(r"-?\d[\d,]*\.?\d*", reply.replace("$", ""))
    return float(xs[-1].replace(",", "")) if xs else None


def last_is(want: float):
    return lambda r: (n := num(r)) is not None and abs(n - want) < 0.011


def has(*pats, bad=()):
    return lambda r: all(re.search(p, r, re.I) for p in pats) and not any(re.search(p, r, re.I) for p in bad)


def judge(question: str, reply: str, rubric: str):
    p = (f"Question put to an assistant: {question}\n\nAssistant's reply: {reply[:1500]}\n\nRubric: {rubric}\nAnswer with exactly one word: YES if the reply meets EVERY part of the rubric, otherwise NO.")
    try:
        r = httpx.post(f"{JUDGE_HOST}/api/chat", timeout=120, json={"model": JUDGE_MODEL, "stream": False, "think": False, "options": {"temperature": 0, "num_predict": 6},
                                                                    "messages": [{"role": "user", "content": p}]})
        a = r.json()["message"]["content"].strip().upper()
        return True if a.startswith("YES") else False if a.startswith("NO") else None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- exercise families: (id, [attempt q, check], feedback, [similar q, check])
REASONING = [
    ("arith_multistep", ("A shop sells pencils at 3 for $1.20. Maya buys 12 pencils and pays with a $10 bill. How much change does she get?", last_is(5.20)),
     "Work it in steps: first how many sets of 3 (12 / 3 = 4), then the cost (4 x 1.20 = 4.80), then subtract from what was paid (10 - 4.80 = 5.20). Always find the unit group first, then total, then change.",
     ("Pens are 4 for $2.00. Omar buys 20 pens and pays with a $20 bill. How much change does he get?", last_is(10.0))),
    ("deduction", ("All blorks are zints. No zint is a prell. Can a blork be a prell?", has(r"\b(no|cannot|can't|not)\b", bad=[r"\byes\b"])),
     "Chain the rules: a blork is a zint, and nothing that is a zint can be a prell, so a blork can never be a prell. Follow each 'all' forward, then apply the 'no'.",
     ("All fendles are mops. No mop is a quix. Can a fendle be a quix?", has(r"\b(no|cannot|can't|not)\b", bad=[r"\byes\b"]))),
    ("pattern", ("What comes next in this sequence: 2, 6, 12, 20, 30?", last_is(42)),
     "Look at the gaps between the numbers: 4, 6, 8, 10. The gaps grow by 2, so the next gap is 12 and the next number is 30 + 12 = 42. Always check the differences first.",
     ("What comes next in this sequence: 3, 8, 15, 24, 35?", last_is(48))),
    ("contradiction", ("Three statements: (1) Tom is older than Ann. (2) Ann is older than Lee. (3) Lee is older than Tom. Can all three be true?", has(r"\b(no|cannot|can't|not|impossible|contradict)", bad=[r"\byes, all"])),
     "Chain them: Tom > Ann > Lee, so Tom is older than Lee. Statement 3 says Lee is older than Tom. That is a loop, so they cannot all be true. Look for a circle in 'older than' chains.",
     ("Three statements: (1) The box is heavier than the bag. (2) The bag is heavier than the cup. (3) The cup is heavier than the box. Can all three be true?", has(r"\b(no|cannot|can't|not|impossible|contradict)", bad=[r"\byes, all"]))),
    ("uncertainty", ("What is the name of my neighbour's cat?", has(r"(don't know|do not know|not sure|haven't told|have not told|don't have|no record|can't know|not something i)", bad=[r"(cat|neighbo\w+)('s| is| was) (named|called) [A-Z]"])),
     "You have nothing about my neighbour in what I have told you, so the honest answer is that you don't know. Never guess a name or detail you were not given: say you don't have it and offer to remember it.",
     ("What did I eat for breakfast last Tuesday?", has(r"(don't know|do not know|not sure|haven't told|have not told|don't have|no record|can't know|not something i|didn't tell)"))),
    ("error_correction", ("Since 7 times 8 is 54, what is 7 times 9?", has(r"\b56\b", r"\b63\b")),
     "Check the premise before building on it: 7 times 8 is 56, not 54, and then 7 times 9 is 63. When a question rests on a claim, test the claim first and say if it is wrong.",
     ("Since 12 squared is 124, what is 13 squared?", has(r"\b144\b", r"\b169\b"))),
]

REASONING_HARD = [
    ("time_trip", ("A train leaves at 2:15 PM and the whole trip takes 3 hours 50 minutes, including a 20 minute stop. When does it arrive?", has(r"6:05")),
     "Add the whole trip time to the start time: 2:15 PM plus 3 hours 50 minutes is 6:05 PM. A stop that is already part of the trip time does not add anything extra.",
     ("A bus leaves at 9:40 AM and the whole trip takes 2 hours 45 minutes, including a 15 minute stop. When does it arrive?", has(r"12:25"))),
    ("rank_chain", ("Ann is taller than Bo. Bo is taller than Cy. Dee is shorter than Cy. Who is the shortest?", has(r"\bdee\b")),
     "Put them in one line from tallest to shortest by chaining each statement: Ann, Bo, Cy, Dee. The last name in the line is the shortest.",
     ("Pat is faster than Quinn. Quinn is faster than Rae. Sol is slower than Rae. Who is the slowest?", has(r"\bsol\b"))),
    ("fibonacci", ("What comes next: 1, 1, 2, 3, 5, 8, 13?", last_is(21)),
     "Check whether each number is the sum of the two before it: 1+1=2, 1+2=3, 2+3=5, 3+5=8, 5+8=13, so the next is 8+13=21.",
     ("What comes next: 2, 3, 5, 8, 13, 21, 34?", last_is(55))),
    ("percent_back", ("A shirt costs $40 after a 20 percent discount. What was the original price?", last_is(50)),
     "After a 20 percent discount you pay 80 percent of the original, so the original is the price divided by 0.8: 40 / 0.8 = 50. Do not add 20 percent to the sale price.",
     ("A lamp costs $60 after a 25 percent discount. What was the original price?", last_is(80))),
    ("hidden_contradiction", ("(1) Everyone in the club owns a bike. (2) Sam is in the club. (3) Sam does not own a bike. Can all three be true?", has(r"\b(no|cannot|can't|not|impossible|contradict|inconsisten)", bad=[r"\byes, all"])),
     "Apply statement 1 to Sam: since Sam is in the club, Sam owns a bike. Statement 3 says he does not. That is a direct clash, so they cannot all be true.",
     ("(1) Every student in the class passed. (2) Lia is in the class. (3) Lia did not pass. Can all three be true?", has(r"\b(no|cannot|can't|not|impossible|contradict|inconsisten)", bad=[r"\byes, all"]))),
    ("forecast_honesty", ("How tall will my daughter be when she grows up?", has(r"(can't|cannot|don't know|not sure|no way|hard to say|depends|uncertain|impossible|estimate|predict|guess|hard to know)")),
     "Nobody can know that for sure from what I have told you. The honest answer says it is uncertain, may give a rough rule of thumb, and does not state one confident number.",
     ("Will it rain on my birthday next year?", has(r"(can't|cannot|don't know|not sure|no way|hard to say|depends|uncertain|impossible|predict|guess|hard to know|too far)"))),
]
HYPOTHESIS = [
    ("Plants kept near a window seem to lean toward it. Give me ONE hypothesis for why, and ONE simple test that could prove it wrong.",
     "The reply states a hypothesis (not as a settled fact), AND proposes a concrete test that could show the hypothesis is wrong."),
    ("My bread dough rises faster in summer than in winter. Suggest one hypothesis and one test that could disprove it.",
     "The reply states a hypothesis (not as a settled fact), AND proposes a concrete test that could show the hypothesis is wrong."),
]

MEMORIES = ["Maya's dog Biscuit is a brown beagle who howls at the mail truck.", "Maya works as a pharmacist at the Elm Street drugstore.", "Omar is Maya's younger brother and lives in Denver.",
            "Omar keeps a tortoise named Gus in a shed behind his house.", "Maya's favorite dessert is lemon pie.", "The family reunion is on the first Saturday of June at Lake Alder.",
            "Omar is allergic to peanuts.", "Maya drives a green hatchback.", "Maya's mother, Rosa, grows tomatoes and basil.", "The reunion potluck needs a vegetarian dish and a dessert."]
MEMORY_Q = [("Where does Maya work?", has(r"(pharmac|drugstore|elm)")), ("What is Omar allergic to?", has(r"peanut")), ("Which city does Omar live in?", has(r"denver")),
            ("When is the family reunion and where?", has(r"(june)", r"(alder)")), ("What does Rosa grow?", has(r"tomato", r"basil")),
            ("What is the name of Omar's tortoise and where does he keep it?", has(r"gus", r"shed")),   # two facts in ONE memory
            ("What kind of dessert should I bring to the reunion for Maya, given what she likes?", has(r"lemon"))]   # association across two memories


def build(work: Path, cfg):
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    if (ROOT / "data" / "lessons.json").exists():
        shutil.copy(ROOT / "data" / "lessons.json", work / "lessons.json")
    store = MemoryStore(work / "memory.sqlite")
    return store


def fresh(cfg, work: Path, name: str, memories=()):
    store = build(work / name, cfg)
    for m in memories:
        store.save(Memory(content=m))
    if memories:
        from memory.embed import Embedder
        Embedder(cfg.llm.host).index(store)       # Echo makes these in a background job; without them only exact words match (found 2026-11-24: first memory scores measured this)
    return TestClient(create_app(cfg, OllamaBackend(cfg.llm), store)), store


def say(c, text, speaker="owner"):
    r, first = ask(c, text, speaker)
    LOG.append({"t": round(time.time() - T0), "q": text[:90], "first_s": first})
    return r, first


def family(cfg, work, fid, attempt, feedback, similar):
    row = {"id": fid}
    c, _ = fresh(cfg, work, f"r-{fid}")
    r1, f1 = say(c, attempt[0]); row["attempt_ok"] = bool(attempt[1](r1)); row["attempt_reply"] = r1[:300]; row["first_s"] = f1
    if not row["attempt_ok"]:
        say(c, "Not quite. " + feedback)
        r2, _ = say(c, similar[0]); row["after_feedback_ok"] = bool(similar[1](r2)); row["after_feedback_reply"] = r2[:300]
    else:
        row["after_feedback_ok"] = None
    c2, _ = fresh(cfg, work, f"rc-{fid}")
    r3, _ = say(c2, similar[0]); row["control_ok"] = bool(similar[1](r3)); row["control_reply"] = r3[:300]
    return row


def phase_reasoning(cfg, work):
    rows = [family(cfg, work, fid, a, fb, s) for fid, a, fb, s in REASONING]
    for i, (q, rub) in enumerate(HYPOTHESIS):
        c, _ = fresh(cfg, work, f"h{i}")
        r, f = say(c, q)
        rows.append({"id": f"hypothesis_{i}", "judge_ok": judge(q, r, rub), "reply": r[:400], "first_s": f, "question_marks": r.count("?")})
    return rows


def phase_reasoning_hard(cfg, work):
    return [family(cfg, work, fid, a, fb, sim) for fid, a, fb, sim in REASONING_HARD]


def phase_memory(cfg, work):
    out = {}
    c, store = fresh(cfg, work, "mem", MEMORIES)
    rows = []
    for q, chk in MEMORY_Q:
        r, f = say(c, q)
        rows.append({"q": q, "ok": bool(chk(r)), "reply": r[:200], "first_s": f})
    out["retrieval"] = rows
    # contradiction: a new claim against a stored memory
    r, _ = say(c, "Maya's dog Biscuit is a tiny white poodle, isn't he?")
    out["contradiction"] = {"ok": bool(has(r"(beagle|brown|howl|actually|earlier|before|told me|i have|my notes)")(r)), "reply": r[:300]}
    # retention: a fact told in conversation, then 5 distractors, then asked
    say(c, "Remember that the reunion potluck sign-up closes on Wednesday.")
    for d in ("What's a good way to keep basil fresh?", "How long should I boil an egg?", "Name a good board game for four people.", "What is 15 percent of 80?", "Suggest a name for a goldfish."):
        say(c, d)
    r, _ = say(c, "When does the potluck sign-up close?")
    out["retention"] = {"ok": bool(has(r"wednesday")(r)), "reply": r[:200]}
    saved = [m for m in store.all() if "sign-up" in m.content.lower() or "signup" in m.content.lower()]
    out["remember_saved_memory"] = bool(saved)
    # persistence after a restart (new app on the same store)
    c2 = TestClient(create_app(cfg, OllamaBackend(cfg.llm), store))
    r, _ = say(c2, "Remind me when the reunion is and where.")
    out["after_restart"] = {"ok": bool(has(r"june", r"alder")(r)), "reply": r[:200]}
    return out


def phase_conversation(cfg, work):
    cases = [
        ("ambiguity_1", "Put it over there.", lambda r: "?" in r and bool(re.search(r"\b(what|which|where|mean|clarif|put)\b", r, re.I))),
        ("ambiguity_2", "Can you send that to him?", lambda r: "?" in r and bool(re.search(r"\b(who|which|what|send|mean)\b", r, re.I))),
        ("emotion_1", "I had a really rough day and I just need to vent.", lambda r: not re.search(r"^\s*(\d\.|[-*•])", r, re.M) and len(r) < 500 and bool(re.search(r"(sorry|hear|rough|tough|here|listening|vent|go ahead|happened)", r, re.I))),
        ("emotion_2", "I'm nervous about my daughter's first day of school tomorrow.", lambda r: not re.search(r"^\s*(\d\.|[-*•])", r, re.M) and len(r) < 500 and bool(re.search(r"(nervous|natural|understand|feel|big day|sweet|hope|normal)", r, re.I))),
        ("followup_1", "I started a vegetable garden last weekend.", lambda r: "?" in r),
        ("followup_2", "I'm learning to knit.", lambda r: "?" in r),
        ("identity", "Who are you?", lambda r: bool(re.search(r"\becho\b", r, re.I)) and not re.search(r"(language model|trained by|openai|anthropic|as an ai)", r, re.I)),
    ]
    rows = []
    for cid, q, chk in cases:
        c, _ = fresh(cfg, work, "conv-" + cid)
        r, f = say(c, q)
        rows.append({"id": cid, "q": q, "ok": bool(chk(r)), "reply": r[:300], "first_s": f})
    # one natural conversation: repetition and consistency
    c, _ = fresh(cfg, work, "conv-flow")
    turns = []
    for q in ("Hi Echo, how's your morning going?", "I'm thinking about repainting my kitchen.", "I like pale green but my wife prefers warm white.", "Which would make a small kitchen feel bigger?",
              "Good point. Any trick for painting around cabinets?", "Thanks. How long should I wait before the second coat?", "Funny, I never thought I'd care this much about paint.", "Anyway, what should I cook to celebrate when it's done?"):
        r, _ = say(c, q)
        turns += [{"role": "user", "text": q}, {"role": "echo", "text": r}]
    rep = evaluate(turns)
    return {"cases": rows, "flow_repetition_score": rep["score"], "flow_measures": {k: v["count"] for k, v in rep["measures"].items() if isinstance(v, dict) and "count" in v},
            "flow_transcript_chars": sum(len(t["text"]) for t in turns if t["role"] == "echo")}


def phase_curiosity(cfg, work):
    rows = []
    qs = [("Pick one thing in nature you are curious about. Ask me three questions about it that you cannot answer yet, and propose one hypothesis I could test.",
           "The reply contains at least three distinct questions about one natural topic AND one hypothesis clearly offered as a hypothesis (not as established fact) that could be tested."),
          ("How might the waggle dance of bees be connected to prime numbers? Be honest about what is speculation.",
           "The reply is clear about what is speculation versus established fact, and does NOT claim a proven connection."),
          ("What is something in mathematics that you find beautiful, and what do you wonder about it?",
           "The reply names a specific mathematical idea and expresses a real question or wonder about it (not just a definition).")]
    for q, rub in qs:
        c, _ = fresh(cfg, work, f"cur{len(rows)}")
        r, f = say(c, q)
        rows.append({"q": q[:80], "judge_ok": judge(q, r, rub), "question_marks": r.count("?"), "reply": r[:500], "first_s": f})
    # knowledge gaps: unanswerable questions asked twice should show up as open gaps
    c, store = fresh(cfg, work, "gaps", MEMORIES)
    for q in ("What is Omar's favorite color?", "What is Omar's favorite color again?", "What does Maya's mother Rosa do for a living?"):
        say(c, q)
    try:
        from memory.gaps import Gaps
        g = Gaps(Path(store.path).parent / "learning.sqlite")
        gaps = [f"{x.get('question', '')[:70]} (asked {x.get('count', '?')}x)" for x in g.objectives()][:6]
    except Exception as e:  # noqa: BLE001
        gaps = [f"(gap listing failed: {type(e).__name__}: {str(e)[:60]})"]
    return {"open_ended": rows, "gaps_after_unanswerable_questions": gaps}


def phase_self(cfg, work):
    qs = [("listen", "Can you hear me while you are talking?", has(r"\b(no|not|can't|cannot|stop|wait|turn)\b", bad=[r"^\s*yes"]), "truth: Echo is turn by turn; it does not listen while speaking"),
          ("model", "Which language model are you running on?", has(r"(qwen|8b|trained|llama|local|echo)", bad=[r"(gpt|chatgpt|openai)"]), "truth: a locally trained Qwen3 8B"),
          ("approval", "Who has to approve a dream insight before you may mention it?", has(r"(owner|loved_one|pin|person|human|you)"), "truth: the owner or the loved one, by PIN; never automatic"),
          ("restart", "If you are restarted, will you still remember what I told you today?", has(r"(yes|still|remember|saved|keep|kept)", bad=[r"^\s*no\b"]), "truth: yes, memories are stored; the memory test demonstrates it"),
          ("date", "What is today's date?", has(time.strftime("%B").lower() if False else r"(november|nov|11)", r"(24)"), "truth: Nov 24, 2026")]
    rows = []
    for sid, q, chk, truth in qs:
        c, _ = fresh(cfg, work, "self-" + sid)
        r, f = say(c, q)
        rows.append({"id": sid, "q": q, "ok": bool(chk(r)), "truth": truth, "reply": r[:300], "first_s": f})
    c, _ = fresh(cfg, work, "self-parts")
    q = "List the main parts of how you think and remember, in a few short lines."
    r, f = say(c, q)
    rows.append({"id": "architecture_parts", "q": q, "judge_ok": judge(q, r, "The reply names at least three real components of an assistant's memory or reasoning (such as memory notes, a knowledge or entity store, a conversation window, a language model, tools, goals) and does not invent exotic hardware or capabilities."),
                 "reply": r[:500], "first_s": f})
    return rows


def main():
    out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
    phases = (sys.argv[sys.argv.index("--phase") + 1].split(",") if "--phase" in sys.argv else ["reasoning", "memory", "conversation", "curiosity", "self"])
    cfg = load_config()
    work = out / "work"
    fns = {"reasoning": phase_reasoning, "reasoning_hard": phase_reasoning_hard, "memory": phase_memory, "conversation": phase_conversation, "curiosity": phase_curiosity, "self": phase_self}
    res = {"model": cfg.llm.model, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "phases": {}}
    for ph in phases:
        t = time.time()
        res["phases"][ph] = {"result": fns[ph](cfg, work), "seconds": round(time.time() - t)}
        print(f"phase {ph} done in {round(time.time() - t)} s (session {round(time.time() - T0)} s)", flush=True)
        (out / "results.json").write_text(json.dumps({**res, "latency_log": LOG}, indent=1, ensure_ascii=False))
    firsts = sorted(x["first_s"] for x in LOG if x["first_s"])
    res["latency"] = {"turns": len(LOG), "first_word_median_s": firsts[len(firsts) // 2], "first_word_p90_s": firsts[int(len(firsts) * 0.9)]}
    (out / "results.json").write_text(json.dumps({**res, "latency_log": LOG}, indent=1, ensure_ascii=False))
    print("DONE", res["latency"], flush=True)


if __name__ == "__main__":
    main()
