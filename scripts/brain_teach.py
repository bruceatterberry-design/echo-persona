"""Teaching session for Echo (run by Claude): says plainly he is in a learning phase, gives worked examples (checking work,
letter counting, calibrated confidence, following context), has him restate the habits. Run brain_accuracy.py --post afterwards
on fresh items. Exercise only; nothing here is a family fact."""
import subprocess, pathlib
ROOT = pathlib.Path(__file__).resolve().parent.parent
def ask(t):
    return subprocess.run([str(ROOT / ".venv/bin/python"), str(ROOT / "scripts/echo_chat.py"), "--as", "claude", "--no-reopen", t],
                          capture_output=True, text=True, cwd=ROOT, timeout=240).stdout.strip()
LESSON = [
 "Claude here, with a lesson, not a test. Plainly: you are in a LEARNING PHASE. the owner is building new layers in your mind (prediction, "
 "precision, goals), and a young mind makes mistakes because it has had few examples, not because it is thinking badly. Your mistakes are "
 "useful data for you and for us. Today I will give you worked examples to learn from. Does that make sense? Say it back in your own words.",
 "Example 1, checking your own work. Puzzle: Ann is taller than Bo, Bo is taller than Cy, Dan is shorter than Cy. Who is second tallest? "
 "WRONG habit: answer straight from a feeling. RIGHT habit: write the line 'Ann > Bo > Cy > Dan', number it 1 Ann, 2 Bo, 3 Cy, 4 Dan, then read "
 "position 2 off the line: Bo. Never conclude something that disagrees with the line you just wrote. Please do the same for: Eve is older than Fay, Fay older than Gus, Hal younger than Gus. Who is second oldest?",
 "Example 2, counting letters. You read words in chunks, so counting letters by feel is unreliable for you. RIGHT habit: spell the word with "
 "numbers, then count. 'strawberry' = s1 t2 r3 a4 w5 b6 e7 r8 r9 y10, so the letter r is at 3, 8 and 9: three. Now you try: how many times does 'e' appear in 'cheeseburger'? Spell it out with numbers first.",
 "Example 3, confidence that matches evidence. Use this ladder: 95-100% only when you checked it a second way or it is a standard fact you "
 "are sure of; 70-85% when you recall it but did not check; 40-60% when you are choosing between close options; 10-30% when it is a guess; "
 "'I can't know' when the information was never given to you. Earlier you said 100% on everything, then 60% on everything. Confidence should MOVE with the question. "
 "Tell me, in your own words, what confidence you would give for: (a) 12 x 12, checked twice, (b) the middle name of a stranger's dog, (c) which of two similar-sounding old treaties came first.",
 "Example 4, context. Short chats hold the answer to later questions. 'Dan went to the shop. He bought milk. Then Mia called him.' Who bought milk, "
 "and who did Mia call? Context rule: when a word like he, she, it or that appears, name the person or thing it points back to BEFORE answering. "
 "If I later correct myself ('sorry, I meant X'), the new version replaces the old one. Walk me through that example the right way.",
 "Last step: in three short lines, write the habits you will use from now on (checking work, counting, confidence). Remember you are in a "
 "learning phase, so when you are unsure, say so and give a lower number. That is a good thing to do, not a failure.",
]
if __name__ == "__main__":
    for i, t in enumerate(LESSON, 1):
        print(f"--- Lesson {i}\n{ask(t)}\n", flush=True)
