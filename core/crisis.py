"""Crisis safety net (the owner 2026-11-25): if anyone talks like they may be in danger, Echo answers at once, in the core, with no
language model, no plugin and no network.

Why in the core: the Mental Wellness plugin has the same instant answer, but a plugin protects only while it is loaded. This does not
depend on anything. The reply names 988 (call or text) and 911, asks if the person is safe, and can never be turned off by a plugin.
For the next 45 minutes the model is told to stay gentle and brief (no jokes, no stories, no advice lists) and the story/pinned
topic stays out of the way.

Rules only: no model call, no network, no files written. The wording of what was said is never logged, only that it happened.
Switch: config/crisis.json {"crisis": "on" | "off"} (default on); environment ECHO_CRISIS overrides.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

SETTINGS = Path(__file__).resolve().parents[1] / "config" / "crisis.json"
WINDOW_S = 45 * 60       # after a crisis phrase, how long the model is kept gentle

CRISIS_RE = re.compile(
    r"\b(?:kill(?:ing)? myself(?!\s+laugh)|end(?:ing)? (?:my|my own) life|end(?:ing)? it all|take my (?:own )?life|"
    r"(?:want(?:ed)? to|wanna|plan(?:ning)? to) die(?!\s+(?:laughing|of embarrassment|from embarrassment))|(?:going to|gonna|plan(?:ning)? to|ready to) end it|"
    r"don'?t want to (?:live|be here|be alive|wake up)|no reason to (?:live|go on)|not worth living|"
    r"suicidal|(?:thoughts?|thinking|think|thought|contemplat\w*|considering|attempt\w*|commit\w*|plan(?:ning)?)\s+(?:of |about |to )?(?:committing |attempting )?suicide|"
    r"better off (?:dead|without me)|"
    r"(?:want(?:ed)?|wanna|going|gonna|plan(?:ning)?|thinking (?:of|about)|tempted|urge|need|about)\s+(?:to\s+)?(?:hurt|harm|cut)(?:ting|ing)? myself|(?:been|keep|keeps|kept) (?:cutting|hurting|harming) myself|"
    r"self[- ]?harm\w*|"
    r"(?:i|i'?ve|i just|i think i|he|she|they) (?:took|taken|swallowed) (?:too many|a (?:whole )?(?:bottle|handful) of)\b[^.?!]{0,20}(?:pills|tablets|meds|medication)|"
    r"(?:i|i'?ve|i just|i think i)\s+(?:took |taken |had )?(?:an )?overdos\w*|"
    r"can'?t (?:go on(?=\s+like this|\s+any ?(?:more|longer)|\W*$)|do this any ?more|take it any ?more|keep going)|"
    r"wish(?:ed)? i (?:was|were) dead|wish i (?:could )?(?:disappear|never wake))\b", re.I)

SAY = ("I'm really glad you told me. You matter, and you do not have to carry this alone. Right now, please call or text 988, the "
       "Suicide and Crisis Lifeline. It's free, it's open all day and night, and a real person will answer. If you are in danger right "
       "now, or have hurt yourself or taken something, call 911. If you can, move away from anything you could hurt yourself with, "
       "and stay near another person. I'm here with you while you reach out. Are you safe at this moment?")
AGAIN = ("I'm still right here with you. Please call or text 988 now; someone is there all day and night. If you are in danger right now, "
         "call 911. Are you safe at this moment?")
CARE_HINT = ("[Earlier, the person said something that suggests they may be in distress or in danger. Be warm, calm and brief. No jokes, no stories, "
             "no lists, no advice-giving, no changing the subject. Ask how they are and listen. Keep 988 (call or text) and 911 easy to find, and "
             "say them again gently if they seem worse. Stay with them in the conversation. You cannot call anyone yourself: never say you will.]")


def mode() -> str:
    m = os.environ.get("ECHO_CRISIS")
    if not m:
        try:
            m = json.loads(SETTINGS.read_text()).get("crisis")
        except Exception:  # noqa: BLE001  missing file = on
            m = None
    return "off" if (m or "on").strip().lower() == "off" else "on"


class Crisis:
    def __init__(self, clock=time.time):
        self.now = clock
        self.at = 0.0
        self.count = 0
        self.new_episode = False

    def check(self, text: str, speaker: str | None = None) -> str | None:
        """The instant answer if this message sounds like danger, else None. (Claude's test/relay messages never count.)"""
        t = text or ""
        if mode() != "on" or speaker == "claude" or t.lstrip().lower().startswith(("(this is claude", "[research")):
            return None
        if not CRISIS_RE.search(t):
            return None
        again = self.active()
        self.new_episode = not again       # the alert to the owner goes out once per episode, not for every repeat
        self.at = self.now()
        self.count += 1
        return AGAIN if again else SAY

    def active(self) -> bool:
        return mode() == "on" and self.at > 0 and self.now() - self.at < WINDOW_S

    def hint(self) -> str | None:
        return CARE_HINT if self.active() else None

    def alert_for(self, speaker: str | None, heard_how: str = "typed") -> str | None:
        """the owner's rule (2026-11-25): if LOVED_ONE trips the check, text the owner. A voice the Mac could not recognise also alerts (it may be her). Typed messages with no
        person attached (the Mac window is usually the owner) and the owner himself never alert: that caused false texts. Once per episode; the text never repeats what was said."""
        if not self.new_episode or speaker == "owner":
            return None
        if speaker != "loved_one" and heard_how != "unknown":
            return None
        who = "the loved one" if speaker == "loved_one" else "Someone at home"
        return (f"{who} said something that sounded like they may be in danger, and Echo gave the 988 / 911 crisis message. "
                "Please check on them now.")


# ---- keeping it out of memory and dreams (the owner 2026-11-25: "nothing goes into dreams") ------------------------------------------
SPAN_PAD_S = 120


def record_span(store, start: float, end: float | None = None) -> None:
    """Remember the time window of a crisis conversation so the summarizer never turns it into a memory (and so never a dream)."""
    try:
        spans = json.loads(store.get_meta("crisis_spans", "[]"))
        spans.append([start - SPAN_PAD_S, (end or start + WINDOW_S)])
        store.set_meta("crisis_spans", json.dumps(spans[-60:]))
    except Exception:  # noqa: BLE001  (never breaks the reply)
        pass


def touches_crisis(store, turns: list[dict]) -> bool:
    """Does this chunk of turns contain danger talk, my crisis answer, or fall inside a recorded crisis window?"""
    try:
        spans = json.loads(store.get_meta("crisis_spans", "[]"))
    except Exception:  # noqa: BLE001
        spans = []
    for t in turns:
        text = t.get("content") or ""
        if CRISIS_RE.search(text) or "Suicide and Crisis Lifeline" in text or "I'm still right here with you. Please call or text 988" in text:
            return True
        ts = float(t.get("ts") or 0)
        if any(a <= ts <= b for a, b in spans):
            return True
    return False
