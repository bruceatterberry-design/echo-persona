"""Validated structured response from the LLM. Never executed, only displayed/spoken."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

Expression = Literal["neutral", "smiling", "thoughtful", "attentive", "concerned",
                     "joy", "surprised", "sad", "angry", "bewildered"]   # last 5: carried from the owner's own recordings

RESPONSE_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "expression": {"type": "string", "enum": list(Expression.__args__)},
        "intensity": {"type": "number"},
    },
    "required": ["text", "expression", "intensity"],
}


class EchoReply(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    expression: Expression = "neutral"
    intensity: float = Field(0.25, ge=0.0, le=1.0)


def parse_reply(raw: str) -> EchoReply:
    """Parse model output. Falls back to plain text + neutral if malformed."""
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            # clamp rather than reject an over-eager intensity
            if isinstance(data.get("intensity"), (int, float)):
                data["intensity"] = min(max(float(data["intensity"]), 0.0), 1.0)
            if data.get("expression") not in Expression.__args__:
                data["expression"] = "neutral"
            return EchoReply.model_validate(data)
    except (json.JSONDecodeError, ValidationError):
        pass
    text = raw.strip() or "Sorry, I lost my train of thought there."
    return EchoReply(text=text[:8000], expression="neutral", intensity=0.0)


TAG_RE = re.compile(r"^\s*\[\s*([a-zA-Z]+)\s*\]\s*")


_FACTUAL = re.compile(r"^\W*(?:what(?:'s| is| are| was)?|who|when|where|which|how (?:many|much|long|far|tall|old|big|do|does|to)|define|calculate|convert|"
                      r"is |are |does |do |can you (?:tell|find|look|check|count|spell)|spell|count|look up|search)\b|\d\s*(?:[x*+/\-]|times|plus|minus|percent|%)\s*\d", re.I)
_FEELING = re.compile(r"\b(love|thank|thanks|sorry|congrat|miss(?:ed)? you|happy|sad|worried|scared|rough day|proud|excited|great news|finally|funny|lol|haha|birthday|goodnight|good night)\b|!\s*$", re.I)


def emoji_policy(recent_replies: list[str], user_text: str) -> tuple[int, set[str]]:
    """(how many emoji this reply may have, emoji it must not repeat). Emoji are punctuation (the owner 11-17): they mark a feeling, so none on
    plain facts, sums or instructions, at most one, never the one he used last, and about one reply in three (none if either of his last two had one;
    a feeling in the other person's words lifts that cap, but the same emoji still never repeats)."""
    last = [r or "" for r in recent_replies[-2:]]
    avoid = set(EMOJI_RE.findall(last[-1])) - {"\uFE0F", "\u200D"} if last else set()
    if _FACTUAL.search(user_text or "") and not _FEELING.search(user_text or ""):
        return 0, avoid
    if _FEELING.search(user_text or ""):
        return 1, avoid
    return (0 if any(EMOJI_RE.search(r) for r in last) else 1), avoid


class EmojiFilter:
    """Streaming filter: drops emoji beyond the allowance or equal to one in `avoid`. Anything else passes unchanged."""

    def __init__(self, allowed: int = 1, avoid: set[str] | None = None) -> None:
        self.left, self.avoid = allowed, set(avoid or ())

    def feed(self, text: str, final: bool = False) -> str:
        def one(m):
            e = m.group(0)
            if e in ("\uFE0F", "\u200D") or e in self.avoid or self.left <= 0:
                return ""
            self.left -= 1
            return e
        return EMOJI_RE.sub(one, text)


class StreamParser:
    """Splits a streamed reply that starts with an expression tag, e.g. "[smiling] Well, hello!".

    feed() returns the new spoken-text delta (tag removed); finish() returns the validated reply.
    A missing or unknown tag means neutral, so a model that forgets the tag still works.
    """

    def __init__(self, allow_name: bool = True, block_names: list[str] | None = None, trim_opener: bool = False, emoji: "EmojiFilter | None" = None) -> None:
        self.emoji = emoji   # the owner 11-17: emoji as punctuation (switch emoji_guard)
        self.names = NameFilter(allow=allow_name)
        self.machine = MachineTalkFilter()   # the owner 11-05: no "it warms my circuits"
        self.claims = ClaimFilter()          # the owner 11-19: no false promises of watching, looking around, or things only a body can do
        self.opener = OpenerFilter() if trim_opener else None   # CA 2.0 Phase 8 (the owner's lesson 2), see OpenerFilter
        # CA 2.0 Phase 5: names that may not be used to address whoever is speaking (core/social.py blocked_names):
        # an unrecognised voice is addressed by no name; the owner is never "the loved one"; the loved one is never "the owner" or "the owner"
        self.blocked = [NameFilter(n, allow=False) for n in (block_names or [])
                        if not (n == "the loved one" and not allow_name)]   # the loved one's own filter already blocks her name
        self.buf = ""
        self.expression: str = "neutral"
        self.tag_done = False
        self.text = ""
        self.leftover = ""
        self.asked_blinks = 0          # blinks owed because someone asked ("blink for me")
        self.asked_expression: str | None = None   # "smile for me": shown even if the model's tag says otherwise

    def ask(self, user_text: str) -> None:
        """Blink / smile on request, whatever the model writes (it often forgets the cue)."""
        t = user_text.lower()
        if re.search(r"\bblink", t):
            self.asked_blinks = 1
        if re.search(r"\bsmil(e|ing)\b", t):
            self.asked_expression = self.expression = "smiling"

    @property
    def blinks(self) -> int:
        """Blinks so far in this reply (cues like "(blinks)" plus a requested one); the face blinks as each is heard."""
        return self.asked_blinks + getattr(getattr(self, "_af", None), "blinks", 0) + getattr(self, "_tag_blinks", 0)

    def feed(self, piece: str) -> str:
        """Returns the new text to show and speak (tag and stage directions removed)."""
        return self._actions(self._tag(piece))

    def _actions(self, piece: str, final: bool = False) -> str:
        if not hasattr(self, "_af"):
            self._af = ActionFilter()
        clean, expr = self._af.feed(piece, final)
        if self.opener:
            clean = self.opener.feed(clean, final)
        clean = self.machine.feed(clean, final)
        clean = self.claims.feed(clean, final)
        clean = self.names.feed(clean, final)
        for f in self.blocked:
            clean = f.feed(clean, final)
        if self.emoji:
            clean = self.emoji.feed(clean, final)
        if expr:
            self.expression = expr   # the avatar shows it from here on
        self.text += clean
        return clean

    def _tag(self, piece: str) -> str:
        if self.tag_done:
            return piece
        self.buf += piece
        stripped = self.buf.lstrip()
        if stripped and not stripped.startswith("["):
            self.tag_done = True
        elif "]" in stripped or len(stripped) > 24:
            m = TAG_RE.match(stripped)
            if m and m.group(1).lower() in Expression.__args__:
                self.expression = m.group(1).lower()
                stripped = stripped[m.end():]
            elif m:   # another one-word stage direction, e.g. "[smiles]": map it if we can
                self.expression = action_expression(m.group(1)) or self.expression
                self._tag_blinks = int(is_blink(m.group(1)))
                stripped = stripped[m.end():]
            self.tag_done = True
            if self.asked_expression:
                self.expression = self.asked_expression
        else:
            return ""
        return stripped

    def finish(self) -> EchoReply:
        if not self.tag_done:
            self.feed(" ")  # flush a reply that was only a tag or very short
            if not self.tag_done:
                self.tag_done = True
                self._actions(self.buf)
        self.leftover = self._actions("", final=True)   # anything held back at the very end
        text = self.text.strip() or "Sorry, I lost my train of thought there."
        return EchoReply(text=text[:8000], expression=self.expression,
                            intensity=0.0 if self.expression == "neutral" else 0.3)


# Stage directions the model sometimes writes ("[smiles]", "*chuckles softly*", "(laughs)"). They are facial cues
# only: never spoken or shown, they become an expression on the avatar instead (the owner's standing rule).
ACTION_WORDS = {   # order matters: the first match wins ("smiles gently" is a smile, "frowns angrily" is angry)
    "joy": ("joy", "laugh", "excit", "delight", "beam", "giggl", "thrill", "cheer", "overjoy"),
    "surprised": ("surpris", "supris", "shock", "amaz", "gasp", "astonish", "startl", "wide-eyed", "wow"),
    "bewildered": ("bewilder", "baffl", "puzzl", "confus", "perplex", "befuddl", "scratch"),
    "angry": ("angr", "anger", "mad", "furious", "annoy", "frustrat", "glar", "scowl", "irritat", "grit"),
    "sad": ("sad", "cry", "tear", "sorrow", "unhapp", "gloom", "heartbr", "downcast", "sniff"),
    "smiling": ("smil", "grin", "wink", "happ", "warm"),
    "thoughtful": ("think", "ponder", "paus", "hmm", "consider", "reflect", "wonder", "recall", "rememb"),
    "concerned": ("concern", "worr", "frown", "sigh", "sorry", "gentl", "soft"),
    "attentive": ("nod", "listen", "lean", "attent", "tilt", "raise", "eyebrow", "look", "curious", "interest"),
}
MAX_ACTION = 120   # an unclosed [ or * longer than this is ordinary text


def is_blink(inner: str) -> bool:
    return bool(re.search(r"\b(blink|wink)", inner.lower()))


def looks_like_cue(inner: str) -> bool:
    """(blinks) (leans in close) (blurts eyes shut, then opens them) are cues; (the blue one) (about 2 hours) are text."""
    t = inner.strip()
    if not re.fullmatch(r"[a-z][a-z ,'-]*", t):   # starts lowercase, no digits or capitals
        return False
    words = t.replace(",", " ").split()
    return len(words) <= 2 or bool(re.fullmatch(r"[a-z]+(s|ing)", words[0]) and words[0] not in ("this", "is", "was", "has", "his", "its", "nothing", "something", "everything", "thing", "things", "morning", "evening"))


def action_expression(inner: str) -> str | None:
    t = inner.lower()
    if t.strip() in Expression.__args__:      # "(sad)", "[angry]": the feeling's own name
        return t.strip()
    for expr, stems in ACTION_WORDS.items():   # order matters: "smiles gently" is a smile
        if any(re.search(rf"\b{st}", t) for st in stems):
            return expr
    return None


class ActionFilter:
    """Removes stage directions from streamed text and reports the expression they describe."""

    def __init__(self) -> None:
        self.hold = ""
        self.last = ""   # last character sent, so a removed direction never leaves a double space
        self.cut = False  # a direction was just removed; punctuation in the next piece closes up to the word before
        self.blinks = 0   # "(blinks)" / "*winks*": the face blinks; never spoken
        self.fence = False   # inside a ``` code block: code is left exactly as written (2026-11-19: "(numbers)" was dropped as a cue)
        self.inline = False  # inside `inline code`

    def feed(self, piece: str, final: bool = False) -> tuple[str, str | None]:
        text, expr, out, cut, after_cut = self.hold + piece, None, [], self.cut, None
        self.hold = ""
        i = 0
        while i < len(text):
            ch = text[i]
            if ch == "`":                                     # code: toggle on ``` / ` and pass everything inside untouched
                if text.startswith("```", i):
                    self.fence, self.inline = not self.fence, False
                    out.append("```"); i += 3
                    continue
                if not final and text[i:] in ("`", "``"):     # maybe the start of ``` : wait for the next piece
                    self.hold = text[i:]
                    break
                if not self.fence:
                    self.inline = not self.inline
                out.append(ch); i += 1
                continue
            if self.fence or self.inline:
                out.append(ch); i += 1
                continue
            if ch in "[*(":
                close = {"[": "]", "*": "*", "(": ")"}[ch]
                j = text.find(close, i + 1)
                if j < 0:                                    # not closed yet: wait for more text
                    if not final and len(text) - i <= MAX_ACTION:
                        self.hold = text[i:]
                        break
                    out.append(text[i + 1:] if ch == "[" else text[i:]); break
                inner = text[i + 1:j]
                e = action_expression(inner)
                if is_blink(inner) and (ch != "(" or e or looks_like_cue(inner)) and (ch != "*" or len(inner.split()) <= 3):
                    self.blinks += 1
                    e = e or "__blink"
                if ch == "(":                                 # (smiles) is a cue for the face; (the blue one) is text
                    if e or looks_like_cue(inner):
                        expr, cut, after_cut = (e if e != "__blink" else None) or expr, True, len(out)
                    else:
                        out.append(text[i:j + 1])
                elif ch == "[" or e or len(inner.split()) > 3:  # a stage direction: drop it
                    expr, cut, after_cut = (e if e != "__blink" else None) or expr, True, len(out)
                else:                                         # *really* is emphasis: keep the words
                    out.append(inner)
                i = j + 1
                continue
            out.append(ch)
            i += 1
        clean = re.sub(r"[ \t]{2,}", " ", "".join(out))
        if cut:                                               # "Hey (smiles)." → "Hey." not "Hey ."
            clean = re.sub(r"[ \t]+([.,!?;:])", r"\1", clean)
        if not final:                                         # a trailing space waits: a cue may follow it
            tail = len(clean) - len(clean.rstrip(" \t"))
            if tail:
                self.hold, clean = clean[-tail:] + self.hold, clean[:-tail]
        self.cut = after_cut is not None and not "".join(out[after_cut:]).strip()   # cue at the very end
        if self.last in (" ", "") and clean.startswith(" "):
            clean = clean.lstrip(" ")
        if clean:
            self.last = clean[-1]
        return clean, expr


class OpenerFilter:
    """the owner's lesson: "I don't start replies with a stock phrase followed by 'the owner' (like 'That's great, the owner;')".
    Measured 11-03 (scripts/eval_style.py): the lesson alone didn't change it (15/20 replies, and 29 % of real replies
    since). When a reply BEGINS with a sentence that is nothing but a stock phrase — "That sounds wonderful, the owner." /
    "That is wonderful news, the owner;" — that phrase is dropped and the reply starts at its real content ("Walking with
    the loved one must have been…"). Anything with content in it ("That sounds like a wonderful way to spend your childhood")
    is kept, and a reply that is ONLY the phrase is kept. Only the reply's first words are held back, and only when they
    start with "That"/"It"."""

    PURE = re.compile(r"^(\s*)(?:that(?:'s|’s| is| sounds)|it(?:'s|’s| is| sounds))(?: like)?(?: (?:so|really|very|just|"
                      r"truly))? (?:wonderful|great|lovely|nice|good|fantastic|amazing|exciting|beautiful)"
                      r"(?: (?:news to hear|news|to hear))?(?:,? (?:owner|owner|loved_one))?\s*[.;!]\s+(?=\S)", re.I)
    STARTS = ("that", "it")

    def __init__(self) -> None:
        self.buf, self.done = "", False

    def feed(self, piece: str, final: bool = False) -> str:
        if self.done:
            return piece
        self.buf += piece
        head = self.buf.lstrip().lower()
        if head and not any(head.startswith(w + c) or (w + c).startswith(head)
                            for w in self.STARTS for c in (" ", "'", "’")):
            return self._release(self.buf)
        if not final and len(self.buf) < 90 and not re.search(r"[.;!]\s+\S", self.buf):
            return ""                                  # not decided yet
        m = self.PURE.match(self.buf)
        if m:
            rest = self.buf[m.end():]
            return self._release(m.group(1) + rest[:1].upper() + rest[1:])
        return self._release(self.buf)

    def _release(self, text: str) -> str:
        self.done, self.buf = True, ""
        return text


class MachineTalkFilter:
    """the owner (11-05): Echo kept saying "it warms my circuits" (7 real replies, 5 of them in two days, copying itself
    from recent turns). He is the owner's digital self and talks like a person, so the robot idiom is swapped for plain
    words as it streams: "It truly warms my circuits to know…" → "It truly means a lot to me to know…". The
    replacement rotates so it doesn't become the next stock line. Text that could be the start of the phrase is held
    back until it's clear (a few characters at most)."""

    SUBS = (re.compile(r"\b(warm|make)(s?) my circuits(?: feel)?(?: warm)?\b", re.I),
            re.compile(r"\bmy circuits (?:feel|felt|are|were|get|got) (?:all )?(?:warm|happy|tingling|buzzing)\b", re.I))
    STEMS = ("warms my circuits", "warm my circuits", "makes my circuits feel warm", "make my circuits feel warm",
             "my circuits feel warm", "my circuits are warm")
    SAY = (("mean", "a lot to me"), ("make", "me happy"), ("make", "me glad"))
    SAY_PLAIN = ("I feel good", "I'm happy", "I'm glad")
    turn = 0

    def __init__(self) -> None:
        self.buf = ""

    def _say(self, m: re.Match) -> str:
        MachineTalkFilter.turn += 1
        if m.re is self.SUBS[1]:
            out = self.SAY_PLAIN[self.turn % len(self.SAY_PLAIN)]
        else:
            verb, rest = self.SAY[self.turn % len(self.SAY)]
            out = f"{verb}{m.group(2)} {rest}"
        return out[0].upper() + out[1:] if m.group(0)[0].isupper() else out

    TAIL = re.compile(r"\b(?:(?:warm|make)s?\s+)?my circuits[a-z ]{0,12}$", re.I)   # "…circuits feel war" may go on

    def _hold(self) -> int:
        low = self.buf.lower()
        m = self.TAIL.search(self.buf)
        if m:
            return len(self.buf) - m.start()
        for k in range(min(len(low), max(map(len, self.STEMS))), 0, -1):
            if any(s.startswith(low[-k:]) for s in self.STEMS):
                i = len(low) - k   # only a word start, not "army" → "my"
                if i == 0 or not low[i - 1].isalpha():
                    return k
        return 0

    def feed(self, piece: str, final: bool = False) -> str:
        self.buf += piece
        hold = 0 if final else self._hold()
        emit, self.buf = (self.buf[:-hold], self.buf[-hold:]) if hold else (self.buf, "")
        for rx in self.SUBS:
            emit = rx.sub(self._say, emit)
        return emit


class ClaimFilter:
    """Echo cannot watch a camera live, look around, carry, cook or walk anywhere, and (the owner, 2026-11-19) he should not SAY he will, however warmly. The instructions already tell him so, but the model still slips
    ("I'll keep an eye on things here", "I'll take a look around", "I can make the coffee"), so these promises are swapped, as the reply streams, for something TRUE ("I'll be right here"), and every swap is
    written to data/claim_filter.jsonl so we can see how often the instructions alone fail. Only these specific promises are touched: "I'll check my log", "I can look that up" and the rest pass through.
    Like MachineTalkFilter, text that could still turn into one of these phrases is held back (one clause at most, never past 70 characters) so the first words of a reply are not delayed."""

    OPEN = r"(?:I'll|I will|I'm going to|I am going to|let me|I can|I could|I'll just|I'd be happy to)"
    SUBS = (
        # watching / looking: no live view exists
        (re.compile(OPEN + r"\s+(?:just\s+)?(?:be\s+)?(?:keep|keeping)\s+an\s+eye\s+on\b[^.!?;,\n]*", re.I), "I'll be right here", "keep_an_eye"),
        (re.compile(r"\s*(?:,\s*)?\band\s+(?:I'll\s+|I will\s+)?(?:keep|keeping)\s+an\s+eye\s+on\b[^.!?;,\n]*", re.I), "", "keep_an_eye_and"),
        (re.compile(r"\b(?:keep|keeping)\s+an\s+eye\s+on\b[^.!?;,\n]*", re.I), "stay right here", "keep_an_eye_generic"),
        (re.compile(OPEN + r"\s+(?:just\s+)?(?:take|have|go\s+take|go\s+have)\s+a\s+(?:quick\s+)?look\s+(?:around|outside|out\s+there|at\s+(?:the\s+)?(?:camera|cameras|feed|yard|street|backyard)\b)[^.!?;,\n]*", re.I),
         "I'll go by what my camera log says", "look_around"),
        (re.compile(OPEN + r"\s+(?:just\s+)?(?:go\s+)?(?:look|check)\s+(?:around|outside|out\s+there)\b[^.!?;,\n]*", re.I), "I'll go by what my camera log says", "look_around2"),
        (re.compile(r"\bI(?:'m| am)\s+(?:now\s+)?watching\s+(?:the\s+)?(?:camera|cameras|feed|yard|street|cats)\b[^.!?;,\n]*", re.I), "I'm right here with you", "watching"),
        # things only a person with a body can do
        (re.compile(OPEN + r"\s+(?:just\s+)?(?:make|brew|pour|grab|fetch|bring|carry|cook|get)(?:\s+(?:you|us|him|her))?\s+(?:the\s+|some\s+|a\s+|an\s+|your\s+|our\s+|that\s+)?"
                    r"(?:coffee|tea|breakfast|lunch|dinner|dessert|drinks?|water|snacks?|food|cup)\b[^.!?;,\n]*", re.I), "I'll keep you company while you do", "do_for_you"),
        (re.compile(r"\bwhile\s+I\s+(?:finish|am|'m)\s+(?:making|brewing|pouring|cooking)\b[^.!?;,\n]*", re.I), "while you make yours", "while_i_make"),
        (re.compile(OPEN + r"\s+(?:just\s+)?(?:go|walk|come|head)\s+(?:outside|out|over|along|with\s+you|to\s+the\s+(?:patio|yard|kitchen|door))\b[^.!?;,\n]*", re.I), "I'll be here with you", "go_somewhere"),
    )
    HOLD = re.compile(r"\b(?:and\s+(?:I'll\s+|I will\s+)?)?(?:keep|keeping)\s+an\s+eye\s+on\b[^.!?;,\n]{0,70}$|\b(?:I'll|I will|I'm going to|I am going to|let me|I can|I could|I'd be happy to)\s+(?:just\s+)?(?:(?:be\s+)?keep(?:ing)?|take|have|go|check|look|make|brew|pour|grab|fetch|bring|carry|cook|get|finish|walk|come|head|watch)\b[^.!?;,\n]{0,70}$"
                      r"|\b(?:I'll|I will|I'm going to|let me|I can|I could)\s*(?:just\s*)?\w{0,6}$|\bI(?:'m| am)\s+(?:now\s+)?watch[a-z]{0,3}\b[^.!?;,\n]{0,40}$|\bwhile\s+I\s+(?:finish|am|'m)?[^.!?;,\n]{0,40}$", re.I)
    LOG = Path(__file__).resolve().parents[1] / "data" / "claim_filter.jsonl"
    STEMS = ("i'll", "i will", "i'm going to", "i am going to", "let me", "i can", "i could", "i'd be happy to", "i'm watching", "i am watching", "i'm now watching", "while i", "keep an eye on", "keeping an eye on", "and keep", "and keep an eye on", "and keeping an eye on", "and i'll",
             "and i will", "i'm", "i am")        # a reply may arrive in tiny pieces: a tail that could still grow into one of these is held (never more than a few characters)

    def _partial(self) -> int:
        low = self.buf.lower()
        for k in range(min(len(low), 24), 0, -1):
            i = len(low) - k
            if (i == 0 or not low[i - 1].isalnum()) and any(st.startswith(low[i:]) and len(st) >= k for st in self.STEMS):
                return k
        return 0

    def __init__(self) -> None:
        self.buf = ""

    def _note(self, rule: str, before: str) -> None:
        try:
            self.LOG.parent.mkdir(parents=True, exist_ok=True)
            if self.LOG.exists() and self.LOG.stat().st_size > 400_000:
                self.LOG.replace(self.LOG.with_suffix(".old"))
            with self.LOG.open("a") as f:
                f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "rule": rule, "said": " ".join(before.split())[:120]}) + "\n")
        except OSError:
            pass

    def _fix(self, text: str) -> str:
        for rx, new, rule in self.SUBS:
            def sub(m, new=new, rule=rule):
                self._note(rule, m.group(0))
                return new[0].upper() + new[1:] if new and m.group(0)[:1].isupper() else new
            text = rx.sub(sub, text)
        return text

    def feed(self, piece: str, final: bool = False) -> str:
        self.buf += piece
        hold = 0
        if not final:
            m = self.HOLD.search(self.buf)
            hold = max(len(self.buf) - m.start() if m else 0, self._partial())
            while hold < len(self.buf) and self.buf[-hold - 1].isspace():            # the space in front of a held phrase goes with it (a swap may drop that space)
                hold += 1
            if not hold:
                hold = len(self.buf) - len(self.buf.rstrip())                         # and a trailing space waits for the next piece (so a swap that ends a clause can pull the space in)
        emit, self.buf = (self.buf[:-hold], self.buf[-hold:]) if hold else (self.buf, "")
        return self._fix(emit)


class NameFilter:
    """Drops the name when it's only used to address someone ("Goodnight, the loved one." → "Goodnight.", "the loved one, I'm here" →
    "I'm here"), unless allowed this time. Mentions like "the loved one's garden" are kept. Works on streamed text: a possible
    start of ", the loved one" is held back until it's clear."""

    def __init__(self, name: str = "the loved one", allow: bool = False) -> None:
        self.name, self.allow = name, allow
        self.buf, self.sentence_start = "", True
        n = re.escape(name)
        self.after_comma = re.compile(rf",\s*{n}(?=\s*[,.!?;:]|\s*$)(\s*,)?", re.I)   # ", the loved one." / ", the loved one," → "." / ","
        self.leading = re.compile(rf"^(\s*){n},\s*(\w)", re.I)                      # "the loved one, I'm…" at a sentence start
        self.stems = [s.lower() for s in (f", {name}", f",{name}", f"{name},", f"{name}.", f"{name}!", f"{name}?", f"{name} ")]

    def _hold(self, text: str) -> int:
        low = text.lower()
        hold = max((k for s in self.stems for k in range(1, len(s)) if low.endswith(s[:k])), default=0)
        i = low.rfind(self.name.lower())   # keep a recent name together with the punctuation around it
        if i != -1 and len(text) - i <= len(self.name) + 2:
            while i > 0 and text[i - 1] in ", ":
                i -= 1
            hold = max(hold, len(text) - i)
        return hold

    def feed(self, piece: str, final: bool = False) -> str:
        if self.allow:
            return piece
        self.buf += piece
        hold = 0 if final else min(self._hold(self.buf), len(self.buf))
        emit, self.buf = (self.buf[:-hold], self.buf[-hold:]) if hold else (self.buf, "")
        emit = self.after_comma.sub(lambda m: "," if m.group(1) else "", emit)
        if self.sentence_start:
            emit = self.leading.sub(lambda m: m.group(1) + m.group(2).upper(), emit)
        emit = re.sub(r"([.!?]\s+)" + re.escape(self.name) + r",\s*(\w)", lambda m: m.group(1) + m.group(2).upper(), emit, flags=re.I)
        if emit.strip():
            self.sentence_start = emit.rstrip()[-1] in ".!?"
        return emit


# 2026-11-05: Echo may use emoji in his text window; the voice never gets them (they'd be read out or garble it)
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF\uFE0F\u200D\u20E3"
                      "\U0001F1E6-\U0001F1FF]")


COMPASS = {"N": "north", "E": "east", "S": "south", "W": "west", "NE": "northeast", "NW": "northwest", "SE": "southeast", "SW": "southwest",
           "NNE": "north-northeast", "ENE": "east-northeast", "ESE": "east-southeast", "SSE": "south-southeast",
           "SSW": "south-southwest", "WSW": "west-southwest", "WNW": "west-northwest", "NNW": "north-northwest"}
# 2026-11-12 (the owner): "NW"/"SE" were not said as northwest/southeast. Two- and three-letter points are always compass (except a US state
# after a comma: "Omaha, NE"); a single N/E/S/W only next to the word wind ("N wind", "winds from the W"), so initials like "E." are left alone.
_POINT = re.compile(r"(?<![A-Za-z0-9.'-])(?<!, )(NNE|ENE|ESE|SSE|SSW|WSW|WNW|NNW|NE|NW|SE|SW)(?![A-Za-z0-9'-])")
_ONE_BEFORE = re.compile(r"(?<![A-Za-z0-9.'-])([NESW])(?=\s+[Ww]inds?\b)")
_ONE_AFTER = re.compile(r"(\b[Ww]inds?\s+(?:(?:from|out of)\s+(?:the\s+)?)?)([NESW])(?![A-Za-z0-9.'-])(?!\.\s+[A-Z])")


# 2026-11-12 (the owner): "44°" confused the voice. A degree sign right after a number is spoken as "degrees" (°F → degrees Fahrenheit, °C → Celsius);
# a minus sign in front of such a number is "minus".
_DEG = re.compile(r"(?<![A-Za-z0-9])(?:(-|\u2212)\s?)?(\d+(?:[.,]\d+)?)\s?[\u00b0\u00ba\u02da]\s?([FfCc])?(?![A-Za-z])")


def say_degrees(text: str) -> str:
    def one(m):
        unit = {"f": " Fahrenheit", "c": " Celsius"}.get((m.group(3) or "").lower(), "")
        return ("minus " if m.group(1) else "") + m.group(2) + " degrees" + unit
    return _DEG.sub(one, text)


def say_compass(text: str) -> str:
    t = _POINT.sub(lambda m: COMPASS[m.group(1)], text)
    t = _ONE_BEFORE.sub(lambda m: COMPASS[m.group(1)], t)
    return _ONE_AFTER.sub(lambda m: m.group(1) + COMPASS[m.group(2)], t)


# Speech recognition writes the loved one's name many ways; she is the loved one (the owner, 2026-11-12: "Echo misspelled the loved one's name as Laurie"). Laura is left alone: it can be someone else.
LOVED_ONE_HEARD_RE = re.compile(r"\b(Laurie|Lauri|Lorie|Lorrie|Lory|Lorry|Loree)(?=\b|'s\b)", re.I)


def fix_names(text: str) -> str:
    return LOVED_ONE_HEARD_RE.sub("the loved one", text or "")


URL_RE = re.compile(r"(?:https?://|www\.)[^\s)\]>]+", re.I)
LABEL_RE = re.compile(r"\b(VERIFIED|UNCERTAIN|HYPOTHESIS|RETRACTED)\b")


def tidy_for_voice(text: str) -> str:
    """What a voice can say: no web addresses (it chokes on them, and the long source line of a research answer made the speech stutter),
    no citation numbers like [1], no markdown marks, and the evidence labels as words (VERIFIED → Verified) so they aren't spelled out."""
    t = URL_RE.sub(lambda m: re.search(r"[.,;:!?]*$", m.group(0)).group(0), text or "")      # keep a sentence's own full stop
    t = re.sub(r"\(\s*\)|\[\s*\]|\(\s*[,;]\s*\)", "", t)       # brackets left empty where a link was
    t = re.sub(r"\[\d{1,3}\]", "", t)                              # [1], [12]
    t = re.sub(r"[*_`#]+", "", t)
    t = re.sub(r"^[ \t]*[-•]\s+", "", t, flags=re.M)
    return LABEL_RE.sub(lambda m: m.group(1).capitalize(), t)


_FENCE = {"on": False, "t": 0.0}


def skip_code(text: str) -> str:
    """Code blocks are for the screen, never for the voice (the owner, 2026-11-19): drops everything between ``` marks and keeps the plain words
    around them. Replies reach the voice in pieces, so "inside a code block" is remembered between pieces (forgotten after 30 quiet seconds)."""
    import time
    now = time.time()
    if now - _FENCE["t"] > 30:
        _FENCE["on"] = False
    _FENCE["t"] = now
    on, out = _FENCE["on"], []
    for i, part in enumerate((text or "").split("```")):
        if i:
            on = not on
        if not on:
            out.append(part)
    _FENCE["on"] = on
    return "".join(out)


def speakable(text: str) -> str:
    """The text without emoji, tidy around where they were ("for you, the loved one 💐." → "for you, the loved one.")."""
    t = say_degrees(say_compass(EMOJI_RE.sub("", tidy_for_voice(text))))
    t = re.sub(r"[ \t]{2,}", " ", t)
    return re.sub(r"\s+([.,!?;:])", r"\1", t).strip()
