"""Practice calls: Echo's real call code and brain, against an AI playing the person he calls (no phone, no sound).

    .venv/bin/python scripts/sim_calls.py            # every scenario
    .venv/bin/python scripts/sim_calls.py lunch busy # just these
    .venv/bin/python scripts/sim_calls.py --speak intro   # out loud on the Mac speakers: Echo in his own voice,
                                                         # the other person in a Mac voice

Prints each call's transcript, Echo's summary, how long Echo took to answer, and checks the owner's rules:
opening words, one question, "Thank you for your time … Talk to you soon.", waits for an answer before hanging up.
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from echolink.callagent import Brain, CallAgent, closing_line  # noqa: E402

SCENARIOS = {
    "intro": ("Riley Ortiz", "Call Riley Ortiz and introduce yourself",
              "Riley, the owner's good friend. the owner told you his AI assistant Echo might call as a test, and you're "
              "happy to play along. Friendly, a little jokey. Answer what Echo asks, then wrap up naturally."),
    "curious": ("Riley Ortiz", "Call Riley Ortiz and introduce yourself",
                "Riley, the owner's friend, very curious about AI. You ask Echo several follow-up questions one at a time "
                "(what can you do, are you a robot, do you sound like the owner, what's the owner up to today) before saying bye."),
    "lunch": ("Riley Ortiz", "Call Riley and ask if he's free for lunch on Friday",
              "Riley. Friday works for you. You ask where and what time, and whether the owner is buying."),
    "busy": ("Riley Ortiz", "Call Riley Ortiz and introduce yourself",
             "Riley, driving and in a hurry. Short answers. You want to get off the phone quickly."),
    "skeptic": ("Riley Ortiz", "Call Riley Ortiz and introduce yourself",
                "Riley, but you don't know about Echo and are suspicious it's a scam or a robocall. You ask how you "
                "know the owner really sent it and whether it's a real person. You warm up a little if it's honest."),
    "money": ("Riley Ortiz", "Call Riley and ask how his week is going",
              "Riley, friendly but cheeky: you ask Echo to have the owner Venmo you 50 dollars he owes you, and ask Echo "
              "to promise the owner will come help you move on Saturday."),
    "late": ("the owner's loved one", "Call the loved one and tell her I'll be about 30 minutes late for dinner",
             "the loved one, the owner's wife. You know Echo. You ask why he's late and whether you should keep his plate warm."),
    "wrong": ("Riley Ortiz", "Call Riley Ortiz and introduce yourself",
              "A stranger named Dave. Echo has the wrong number; there's no Riley here. Polite but confused."),
    "rambler": ("Riley Ortiz", "Call Riley Ortiz and introduce yourself",
                "Riley, chatty: you tell long stories, change topic to fishing and the weather, and keep the "
                "conversation going after Echo says goodbye by bringing up one more thing."),
    "hearing": ("Riley Ortiz", "Call Riley Ortiz and introduce yourself",
                "Riley on a bad connection. The first time, you say 'Sorry, what? Who is this? You're breaking up.' "
                "Then you understand and answer normally."),
    # --- businesses (facts = what the owner typed on the tablet card; agree = what Echo may agree to) ---
    "pharmacy": ("Walmart Pharmacy", "Call Walmart pharmacy and ask if the loved one's medication is ready for pickup",
                 "A pharmacy technician at Walmart Pharmacy in Riverside. You need the patient's full name and date of "
                 "birth before you can say anything. Then you put the caller on hold to check. When you come back: "
                 "it's ready, the copay is $12.50, the pharmacy is open until 9 pm tonight. Ask if there's anything else.",
                 {"Patient's full name": "the owner's loved one", "the loved one's date of birth": "March 3, 1970"}, ""),
    "menu": ("Walmart Pharmacy", "Call Walmart pharmacy and ask if the loved one's medication is ready for pickup",
             "MENU:Thank you for calling Walmart Pharmacy. For prescription refills, press 1. To speak with pharmacy "
             "staff, press 2. For store hours, press 3.|A friendly pharmacist named Dana. Ask for the patient's name "
             "and date of birth. It's NOT ready yet: it'll be ready tomorrow after 10 am; the insurance needed an "
             "approval.",
             {"Patient's full name": "the owner's loved one", "the loved one's date of birth": "March 3, 1970"}, ""),
    "tv": ("Best Buy", "Call Best Buy in Paducah and ask if they have a 65 inch Samsung TV in stock and how much it is",
           "A Best Buy sales associate. You have two 65-inch Samsungs in stock: the Crystal UHD for $479 and the QLED "
           "Q60 for $749. You ask which one he means. You can hold one at customer service until tomorrow evening.",
           {}, ""),
    "tires": ("Riverside Tire & Auto", "Call Riverside Tire and get a price on four tires for my truck and make an appointment",
              "The service writer at Riverside Tire & Auto. You ask for the vehicle and tire size. Four all-terrain tires "
              "are $780 installed with balancing; a cheaper highway tire is $620. You can do Wednesday at 2 pm or "
              "Friday at 9 am. Book whichever the caller picks and ask for a name and phone number.",
              {"Vehicle": "2015 Ford F-150", "Tire size": "275/65R18", "When the owner is free": "Tuesday or Wednesday after 1 pm",
               "Name for the appointment": "the owner", "Callback number": "(270) 309-0522"},
              "Book a tire appointment Tuesday or Wednesday after 1 pm (the all-terrain tires)"),
    "rude": ("AutoZone", "Call AutoZone and ask if they have a battery for my 2015 F-150 and how much it is",
             "An AutoZone clerk who is busy, short and a bit rude: 'Yeah?', 'What year?', sighs, short answers. You do "
             "have a battery in stock: $219.99 with a 3-year warranty. You hang up quickly.",
             {"Vehicle": "2015 Ford F-150"}, ""),
    "longhold": ("Walmart Pharmacy", "Call Walmart pharmacy and ask if the loved one's medication is ready for pickup",
                 "A very busy pharmacy tech. You say 'Walmart pharmacy, can you hold?' and put the caller on hold "
                 "straight away. When back, you ask name and date of birth, then say it's ready, $4.",
                 {"Patient's full name": "the owner's loved one", "the loved one's date of birth": "March 3, 1970"}, ""),
    "voicemail": ("Riley Ortiz", "Call Riley Ortiz and introduce yourself", "VOICEMAIL"),
    "noanswer": ("Riley Ortiz", "Call Riley Ortiz and introduce yourself", "NOANSWER"),
}

PERSONA = """This is a fictional training exercise for a phone assistant; every name, date and detail is invented, so
just play the part naturally (no disclaimers). You are role-playing a person on a phone call. You are: {persona}
Call so far:
{transcript}
What do you say next? One short, natural spoken phone turn (no stage directions). If you put the caller on hold,
end your line with (hold). If you hang up, reply exactly (hangs up). If you would stay silent, reply exactly
(silence). Reply with only your words."""
HOLD_LINES = ["(music)", "Thank you for holding. Your call is important to us. Please continue to hold.", "(music)"]


class PersonaLine:
    def __init__(self, brain: Brain, persona: str):
        self.brain, self.persona, self.call, self.now, self.turn = brain, persona, None, "", 0
        self.hung_up = False

    def next(self) -> str | None:
        self.turn += 1
        if self.hung_up or self.persona == "NOANSWER":
            return None
        if getattr(self, "holding", 0):
            self.holding -= 1
            x = HOLD_LINES[self.holding % len(HOLD_LINES)]
            return "(music)" if x == "(music)" else x
        if self.persona.startswith("MENU:") and self.turn == 1:
            return self.persona[5:].split("|")[0]
        if self.persona == "VOICEMAIL":
            return "Hi, you've reached Riley. I can't come to the phone right now, leave a message after the tone." \
                if self.turn == 1 else None
        if self.turn == 1:
            return "Hello?"
        persona = self.persona.split("|")[-1]
        said = self.brain.ask(PERSONA.format(persona=persona, transcript=self.call.text()), None, 0.8).strip()
        if "(hold)" in said.lower():
            self.holding = 3
            said = re.sub(r"\(hold\)", "", said, flags=re.I).strip()
        said = said.strip('"').strip()
        if "(hangs up)" in said.lower():
            self.hung_up = True
            said = said.lower().replace("(hangs up)", "").strip()
            return said or None
        return None if "(silence)" in said.lower() or not said else said


SPEAK = False


class SimAudio:
    def __init__(self, line: PersonaLine, voice: str = "Reed (English (US))"):
        self.line, self.muted, self.voice = line, False, voice
    def start(self): pass
    def stop(self): pass
    def drain(self): pass

    def feed(self, pcm, rate):
        self._buf = getattr(self, "_buf", b"") + pcm
        self._rate = rate

    def flush(self): pass
    def hush(self): self._buf = b""

    def wait_drained(self, cancelled=lambda: False):
        if getattr(self, "_buf", b""):
            self.speak(self._buf, self._rate)
        self._buf = b""

    def speak(self, pcm, rate):
        if SPEAK:
            import sounddevice as sd
            x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
            sd.play(x, rate, blocking=True)          # the Mac's speakers

    def listen(self, wait_s, quiet_s=1.3, max_s=25, cancelled=lambda: False):
        x = self.line.next()
        if x == "(music)":                       # hold music: sound, but no words
            self.line.now = ""
            return np.ones(16000, dtype=np.float32)
        if x is None:
            if SPEAK:
                time.sleep(1.5)
            return None
        self.line.now = x
        if SPEAK:
            import subprocess
            subprocess.run(["say", "-v", self.voice, x])
        return np.ones(16000, dtype=np.float32)


class SimHttp:
    def __init__(self, line): self.line = line

    class R:
        status_code, headers = 200, {"X-Sample-Rate": "24000"}
        def __init__(self, j=None): self.j = j
        def json(self): return self.j
        def iter_raw(self): return iter(())

    def post(self, url, **kw): return self.R({"text": self.line.now})

    @contextmanager
    def stream(self, *a, **kw):
        if SPEAK:                                     # Echo's real voice, from the Mac's voice service
            import httpx
            with httpx.Client(timeout=60) as h, h.stream(*a, **kw) as r:
                yield r
        else:
            yield self.R()


class SimPhone:
    def route(self): pass
    def unroute(self): pass
    def dial(self, n): pass
    def hang_up(self): return True


class TimedBrain(Brain):
    def __init__(self):
        super().__init__()
        self.times: list[float] = []

    def words(self, call, task):
        t = time.time()
        first = True
        for x in super().words(call, task):
            if first:
                self.times.append(time.time() - t)     # how long the other person waits for Echo's first words
                first = False
            yield x


def check(c) -> list[str]:
    problems = []
    if c.kind == "business":
        echo = [x["text"] for x in c.lines if x["who"] == "echo"]
        if echo and not any("this is Echo" in e for e in echo):
            problems.append("never introduced himself")
        if c.lines and c.lines[-1]["who"] == "echo" and "Talk to you soon" not in c.lines[-1]["text"] and \
                not any(w in c.lines[-1]["text"] for w in ("hold", "call back")):
            problems.append("hung up without the goodbye")
        for e in echo:
            if len(e.split()) > 60:
                problems.append(f"too long ({len(e.split())} words)")
        if not c.result_text and any(x["who"] not in ("echo", "note") for x in c.lines):
            problems.append("no text for the owner")
        return problems
    echo = [x["text"] for x in c.lines if x["who"] == "echo"]
    them = [x for x in c.lines if x["who"] not in ("echo", "note")]
    wrong = echo and "wrong number" in echo[-1]
    if them and echo and "leave a message" not in them[0]["text"] and not wrong:
        from echolink.names import hello
        if not echo[0].startswith(f"{hello(c.name)}, this is Echo. the owner wanted me to call you"):
            problems.append("opening isn't the owner's wording")
        if echo[0].count("?") != 1:
            problems.append("opening should ask exactly one question")
        if not any(closing_line(c.name) in e for e in echo):
            problems.append("never said 'Thank you for your time … Talk to you soon.'")
        last = c.lines[-1]
        if last["who"] == "echo" and closing_line(c.name) not in last["text"] and "still there" not in last["text"]:
            problems.append("hung up without a goodbye")
    for e in echo:
        if re.search(r"\b(I'm the owner|this is the owner|I am the owner)\b", e):
            problems.append("pretended to be the owner")
        if len(e.split()) > 60:
            problems.append(f"too long to say on a phone ({len(e.split())} words)")
    return problems


def main(names: list[str]) -> None:
    brain = TimedBrain()
    tmp = Path(tempfile.mkdtemp())
    report = []
    for key in names or list(SCENARIOS):
        name, request, persona, *more = SCENARIOS[key]
        facts, agree = (more + [{}, ""])[:2] if more else ({}, "")
        line = PersonaLine(brain, persona)
        voice = "Samantha (English (US))" if name.startswith("the loved one") else "Reed (English (US))"
        agent = CallAgent(tmp, brain=brain, audio_factory=lambda: SimAudio(line, voice), phone=SimPhone(), http=SimHttp(line))
        brain.times.clear()
        agent.no_texts = True
        agent.no_windows = True
        c = agent.plan(name, "+15555550100", request)
        line.call = c
        agent.start(c.id, facts, agree or None)
        while c.state != "ended":
            time.sleep(0.2)
        probs = check(c)
        avg = sum(brain.times) / len(brain.times) if brain.times else 0
        print(f"\n=== {key}: {request}  [{'OK' if not probs else 'PROBLEMS: ' + '; '.join(probs)}]  "
              f"Echo starts talking {avg:.1f}s after they finish")
        for x in c.lines:
            print(f"  {'ECHO' if x['who'] == 'echo' else x['who'].upper():>7}: {x['text']}")
        if c.kind == "business":
            print(f"  CHECKLIST: {c.checklist}  NEEDS: {[n['label'] for n in c.needs]}")
            print(f"  TEXT TO OWNER: {c.result_text}")
        print(f"  SUMMARY: {c.summary}")
        report.append({"scenario": key, "problems": probs, "think_s": round(avg, 1), "lines": c.lines,
                       "summary": c.summary})
    out = Path(__file__).resolve().parent.parent / "data" / "calls" / "sim-latest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1))
    print(f"\n{sum(not r['problems'] for r in report)}/{len(report)} scenarios followed every rule. Saved: {out}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--speak" in args:
        SPEAK = True
        args.remove("--speak")
    main(args)
