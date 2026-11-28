"""Social cognition (CA 2.0 Phase 5): small, transparent rules for three failures measured on 2026-11-03
(scripts/eval_social.py, real model, copy of memory):

1. Names — an unrecognised voice was greeted "Hello, the loved one" (2/2 runs) and the owner was once called "the loved one". The prompt
   already says not to; the model does it anyway. blocked_names() tells the reply filter (core/schema.py NameFilter)
   which names may NOT be used to address the person speaking: the reply is fixed before it is shown or spoken.
2. "I'm fine, really" right after "My brother passed away last month" got "That is good to hear" (2/2). If someone
   shared something painful recently and now brushes it off, a one-time note asks for a gentle acknowledgement.
3. "It's freezing in here" got "would you like me to turn on a heater / adjust the settings" (2/2): Echo can't. When a
   message is about something physical in the room, a one-time note says what he can't do.
Notes start with "[Social note:" and are stripped from the stored conversation (never repeated later). Interpretations
are offered as possibilities, never stated as facts about the person's feelings.
"""
from __future__ import annotations

import re
import time

PEOPLE = ("the loved one", "the owner", "the owner")

SAD = re.compile(r"\b(?:passed away|died|funeral|lost (?:my|our|his|her)|cancer|diagnos\w*|hospital|divorc\w*|"
                 r"miscarriage|laid off|lost my job|put (?:him|her) down|put to sleep|grief|grieving|"
                 r"(?:really |so |very )?(?:sad|depressed|lonely|heartbroken))\b", re.I)
BRUSH_OFF = re.compile(r"^\W*(?:(?:i'?m|i am) (?:fine|ok|okay|alright|all right|good)|it'?s (?:fine|ok|okay|nothing)|"
                       r"don'?t worry(?: about (?:it|me))?|no big deal|i'?ll (?:be|get) (?:fine|ok|over it)|"
                       r"(?:never ?mind|forget it))\b", re.I)
PHYSICAL = re.compile(r"\b(?:freezing|(?:so|too|really) (?:cold|hot|dark|bright|loud|noisy)|boiling in here|"
                      r"turn (?:up|down|on|off) the (?:heat|air|lights?|tv|fan)|can'?t see|it'?s dark)\b", re.I)
RECENT_S = 24 * 3600

# 2026-11-24 (the owner, measured, scripts/eval_social.py): "I can't remember where I put my glasses" got generic sympathy
# ("I'm sorry to hear that... let me know if you need help with anything else") in one run but real engagement
# ("did you last wear them in the morning, or before that project?") in another -- the same small, everyday
# frustration, inconsistently handled. This is not grief (SAD/BRUSH_OFF, above): nobody is hurt, there's a concrete
# next thing to think through together.
_ITEM = r"(?:glasses|keys|phone|wallet|remote|charger|shoes|purse|watch|bag|umbrella)"
MISPLACED = re.compile(rf"\b(?:can'?t find (?:my|our|his|her|the) {_ITEM}|can'?t remember where (?:i|we|he|she|they) "
                       rf"(?:put|left)|(?:lost|misplaced) (?:my|our|his|her) {_ITEM}|where (?:did|on earth did) "
                       rf"(?:i|we) (?:put|leave)|forgot where (?:i|we) (?:put|left))\b", re.I)


# 2026-11-19 (the owner): Echo called him "the owner" and then "echo". the loved one must never be called the owner or Echo; "Echo" (Echo's old name) is nobody's
# pet name from Echo now, so it is dropped when used to address anyone, typed or spoken, recognised or not.
ADDRESS_NEVER = ["Echo"]


def blocked_names(speaker: str | None) -> list[str]:
    """Names that must not be used to address whoever is speaking."""
    if speaker == "unknown":
        return list(PEOPLE) + ADDRESS_NEVER   # not sure who it is: no names at all
    if speaker == "owner":
        return ["the loved one", "the owner"] + ADDRESS_NEVER   # the owner, 2026-11-24 (measured, scripts/eval_social.py): "I can try, the owner" -- Echo is not one of his kids
    if speaker == "loved_one":
        return ["the owner", "the owner"] + ADDRESS_NEVER
    return list(ADDRESS_NEVER)                # typed: as before, except Echo


def recent_pain(turns: list[dict], now: float | None = None, speaker: str | None = None) -> str | None:
    """The person's OWN recent words about something painful (last 8 messages, last 24 h), if any.
    11-17 review: it used to ignore who said it, so one household member's bereavement or diagnosis could be quoted back as another person's disclosure.
    Now a turn counts only if it was said by the current speaker; turns nobody could be matched to count only for an unmatched speaker (and never for the owner or the loved one)."""
    now = now or time.time()
    for t in reversed(turns[-8:]):
        who = t.get("speaker") if t.get("speaker") in ("owner", "loved_one") else None
        if who != (speaker if speaker in ("owner", "loved_one") else None):
            continue
        if t.get("role") == "user" and now - (t.get("ts") or now) < RECENT_S and SAD.search(t.get("content") or ""):
            return re.sub(r"\s+", " ", t["content"]).strip()[:160]
    return None


def note(text: str, turns: list[dict], now: float | None = None, speaker: str | None = None) -> str:
    """The one-time social note for this message ("" when none applies)."""
    out = []
    if len(text.split()) <= 12 and BRUSH_OFF.search(text) and (pain := recent_pain(turns, now, speaker)):
        out.append(f"[Social note: earlier they told me: \"{pain}\". \"{text.strip()[:60]}\" may not be the whole story. "
                   "I gently acknowledge what they shared and leave room to talk; I don't say \"good to hear\" or change "
                   "the subject, and I don't tell them how they feel.]")
    if PHYSICAL.search(text):
        out.append("[Social note: this is about something physical in the room. I can't change heat, lights or devices "
                   "and I never offer to; I respond to how they feel and may suggest what they could do.]")
    if MISPLACED.search(text):
        out.append("[Social note: a small everyday frustration, not grief -- something misplaced or forgotten. I help "
                   "them think it through (when they last had it, where they were, what they were doing) rather than "
                   "only saying I'm sorry.]")
    return "\n".join(out)
