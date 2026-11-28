"""Pinned topics: a story, analogy or project that the owner and Echo are building together stays ONE open thread.

Why (2026-11-14): the lighthouse-keeper story was built over many turns, but EDIM names threads from word fragments of
the owner's own turns, so the story (including what Echo contributed) had no thread. Next morning Echo had only loose notes,
mis-heard "keeper", and at 12:22 invented a different story. This module keeps a short, running, verbatim-ish record of
the shared piece and offers it back as one note, so "continue the story" continues THAT story.

Rules only: no model call, no network, no memory-database access. State: data/pinned_topics.json (small, capped).
Switch: config/pinned.json {"pinned": "on" | "shadow" | "off"}; environment ECHO_PINNED overrides. Off/shadow: nothing is
added to what the model reads. Every call is wrapped by the caller; a failure means the turn goes on as before.
Looks (pictures Echo was shown) are attached with add_look(): their description joins the active piece.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "data" / "pinned_topics.json"
SETTINGS = ROOT / "config" / "pinned.json"
LIBRARY = ROOT / "data" / "story_library.json"     # every story ever told, kept (the live list below holds only the last 8)
LIBRARY_RULE = ("FICTION. These are stories the owner and Echo made up together. Echo may remember them as stories and dream about them "
                "creatively (what-ifs, new scenes, remixes, symbols). Nothing in them is a fact: never turn a character, pet, place or "
                "event into a memory, a personality note, a lesson or an insight about the real family.")
CAPS = {"topics": 8, "lines": 14, "line_chars": 260, "keys": 14, "looks": 6}
STALE_S = 3 * 86400           # a piece not touched for 3 days is paused (kept, but only offered when named again)
NOTE_CHARS = 2200
RECENT_S = 15 * 60            # a turn this soon after the piece was touched may still be offered the story note
LIVE_S = 5 * 60               # ...but only a turn this soon (a real back-and-forth) may JOIN the piece without naming it
                              # (2026-11-25: a picture refreshed the clock and the owner's own life talk was filed into the Jupiter story)
# plain work or life, never story: a sum, a look-up, a research request, a "show me": the story must not follow it
NOT_STORY = re.compile(r"^\s*\[Research|\d\s*[,+*/×x-]\s*\d|\b(?:mean|median|average|calculate|convert|how many|how much|what time|"
                       r"weather|show me|search for|look up|prompt|paradox)\b", re.I)
QUESTION = re.compile(r"\?\s*$|^\s*(?:\(.{0,80}?\)\s*)?(?:look up|search|find|what(?:'s| is| are| time)?|who|when|where|how (?:tall|many|much|far|old|long)|"
                      r"which|is|are|does|do|can you tell|what's)\b", re.I)

_STOP = set("""a an the and or but if so of to in on at by for with from into about as is are was were be been being am i you he
she it we they my your our his her this that these those do does did can could would will shall let lets let's make tell write
create build start begin story analogy poem idea together me us please just some one then than too very really want like
echo owner hey okay ok yes no now""".split())
START = re.compile(r"\b(?:let'?s|lets|i(?:'d| would)? (?:like|want) (?:to|us to)|can we|could we|shall we|we(?:'ll| will| can)|help me|"
                   r"i(?:'m| am) going to|going to|how about|why don'?t we)\b.{0,40}\b(?:make|tell|write|create|build|start|begin|compose|"
                   r"imagine|invent|craft|come up with|work on|do)\b.{0,30}\b(story|analogy|poem|song|parable|tale|fable|metaphor|"
                   r"plan|project|game)\b|\b(?:story|analogy|parable|tale|fable)\b.{0,30}\b(?:about|of|with)\b|"
                   r"\b(?:once upon a time|imagine (?:a|an|there)|picture (?:a|an) )|"
                   r"\b(?:how about if we|what if we|let'?s pretend|pretend (?:we|that|you))\b", re.I)
END = re.compile(r"\b(?:that'?s (?:the end|enough|all) (?:of|for) (?:the|our) (?:story|piece)|the end|we(?:'re| are) done with (?:the|our) "
                 r"(?:story|analogy|project)|drop the story|forget the story|let'?s (?:stop|end) the story)\b", re.I)
CONTINUE = re.compile(r"\b(?:our|the|that|this|your|my) (?:story|analogy|tale|parable|poem|project)\b|\bremember (?:the|our) \w+|"
                      r"\bcontinue\b|\bkeep going\b|\bgo on\b|\bwhat happens next\b|\bwhere (?:were|did) we\b", re.I)


# "our story about going to Jupiter": names a NEW subject for the story. If it shares fewer than two words with the open piece, it is a
# different piece, not a continuation (2026-11-25: the Jupiter story was filed under a pirate story from three days before).
ABOUT = re.compile(r"\b(?:story|analogy|tale|parable|poem|adventure)\s+(?:about|of)\s+(.{4,120})", re.I)

LOOKUP_HINT = ("[You may use what you looked up, but only as background for the story. Work one or two real details into the telling "
               "in your own words (no \"NASA says\", no list of facts), then carry the story forward from where it stopped and end on "
               "the next moment of the story. The story is still the subject.]")
KEEP_OUT_HINT = ("[Answer only what he asked, in plain words. Do not mention, hint at or continue the story, its characters or its setting in "
                 "this answer, and do not offer to go back to it.]")
RESUME_HINT = ("[A story is still open between you and him. After you answer this question, add one short, natural sentence offering to "
               "carry on with the story from where it stopped, naming where it was.]")


def mode() -> str:
    m = os.environ.get("ECHO_PINNED")
    if not m:
        try:
            m = json.loads(SETTINGS.read_text()).get("pinned")
        except Exception:  # noqa: BLE001  missing file = off
            m = None
    m = (m or "off").strip().lower()
    return m if m in ("off", "shadow", "on") else "off"


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z][a-z'-]{2,}", (text or "").lower()) if w not in _STOP]


def _clip(text: str, n: int) -> str:
    t = re.sub(r"\s+", " ", (text or "").replace("\n", " ")).strip()
    return t if len(t) <= n else t[: n - 1].rsplit(" ", 1)[0] + "…"


def _strip_cues(text: str) -> str:
    """Face-only cues ((smiles), [nods], *laughs*) and emoji are never part of the story's record."""
    t = re.sub(r"\([^)]{0,40}\)|\[[^\]]{0,40}\]|\*[^*]{0,40}\*", "", text or "")
    return re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", t)


class Pinned:
    def __init__(self, path: Path | None = None, clock=time.time):
        self.path = path or PATH
        self.library_path = LIBRARY if path is None else self.path.with_name("story_library.json")
        self.now = clock
        self.mode = mode()
        self.state: dict = {"v": 1, "topics": [], "active": None}
        self.last_used: str | None = None
        self._plain_work = False
        self.on_topic = False     # did THIS turn belong to the open piece? (off-topic questions neither join it nor get it back)
        try:
            self.state.update(json.loads(self.path.read_text()))
        except Exception:  # noqa: BLE001  fresh start
            pass

    # ---- storage
    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1))
            tmp.replace(self.path)
        except OSError:
            pass
        self._archive()

    def _archive(self) -> None:
        """Keep every story, as fiction, for remembering and dreaming (the live list drops the oldest after 8)."""
        try:
            try:
                lib = json.loads(self.library_path.read_text())
            except Exception:  # noqa: BLE001
                lib = {}
            stories = lib.get("stories", {})
            for t in self.state["topics"]:
                if len(t.get("lines", [])) < 2 and t["id"] not in stories:
                    continue
                keep = stories.get(t["id"], {})
                lines = [dict(l) for l in t["lines"]]
                old = keep.get("lines", [])
                if old and lines and len(old) > len(lines):        # the live copy was trimmed to 14 lines: the library keeps more
                    seen = {(l["who"], l["text"]) for l in old}
                    old += [l for l in lines if (l["who"], l["text"]) not in seen]
                    lines = old
                stories[t["id"]] = {"id": t["id"], "title": t["title"], "kind": t.get("kind", "story"), "state": t.get("state"),
                                    "created": t.get("created"), "touched": t.get("touched"), "fiction": True,
                                    "lines": lines[:2] + lines[2:][-60:], "looks": t.get("looks", [])}
            out = {"rule": LIBRARY_RULE, "stories": stories}
            tmp = self.library_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1))
            tmp.replace(self.library_path)
        except OSError:
            pass

    def _get(self, tid) -> dict | None:
        return next((t for t in self.state["topics"] if t["id"] == tid), None)

    def active(self) -> dict | None:
        t = self._get(self.state.get("active"))
        return t if t and t.get("state") == "open" else None

    # ---- the turn
    def user(self, text: str, speaker: str | None = None) -> None:
        """Called with each thing the owner (or anyone) says, before the reply is made."""
        now = self.now()
        text = text or ""
        self.on_topic = False
        self._plain_work = bool(NOT_STORY.search(text))
        if END.search(text) and self.active():
            t = self.active(); t["state"] = "done"; t["ended"] = now; self.state["active"] = None; self._save(); return
        hit = self._match(text)
        about = ABOUT.search(text)
        if hit is not None and about and len(set(_words(about.group(1))) & set(hit["keys"][: CAPS["keys"] * 2])) < 2 and START.search(text):
            hit = None                    # it names a new subject: a new piece, not the old one
            self._open(text, now, subject=about.group(1))
        if hit is not None:
            self.state["active"] = hit["id"]; hit["touched"] = now; hit["state"] = "open"
        elif START.search(text) and not (about and self.active() and self.active()["touched"] == now):
            self._open(text, now, subject=about.group(1) if about else None)
        t = self.active()
        # 2026-11-16: an unrelated question (a look-up, a sum, the weather) used to join the open story and refresh it, so the
        # lighthouse keeper turned up in every answer for days. Only turns that name the piece, start it, or follow it
        # closely (recent, and not a plain question) belong to it.
        self.on_topic = bool(t is not None and (hit is not None or START.search(text)
                             or (now - t.get("touched", 0) < LIVE_S and not QUESTION.search(text) and not NOT_STORY.search(text))))
        if self.on_topic:
            t.pop("offered", None)       # he is in the story again: a later question may be offered the way back once more
        if self.on_topic and len(text.strip()) > 3 and not re.search(r"\blook at this (?:picture|photo|image)\b", text, re.I):
            self._add(t, "user", text, speaker)
        self._save()

    def reply(self, text: str) -> None:
        """Called with Echo's reply. His own contribution to the piece is part of the piece."""
        t = self.active()
        if t is not None and self.on_topic:
            self._add(t, "echo", text)
            t["touched"] = self.now()
            self._save()

    def add_look(self, description: str, label: str = "") -> bool:
        """A picture Echo was shown (Visual Intelligence 'Look'): its description joins the open piece, if there is one."""
        t = self.active()
        if t is None or not description.strip():
            return False
        if self.now() - t.get("touched", 0) > RECENT_S:    # an old piece is not the reason for a picture taken now
            return False
        looks = t.setdefault("looks", [])
        looks.append({"at": self.now(), "label": label[:60], "text": _clip(description, 300)})
        del looks[: -CAPS["looks"]]
        self._save()      # (no refresh of "touched": a picture must not bring a quiet story back to life)
        return True

    # ---- internals
    def _open(self, text: str, now: float, subject: str | None = None) -> dict:
        kind = (START.search(text) and re.search(r"\b(story|analogy|poem|song|parable|tale|fable|metaphor|plan|project|game)\b", text, re.I))
        keys = list(dict.fromkeys(_words(subject or text)))[: CAPS["keys"]]
        t = {"id": f"p{int(now)}", "title": _clip(" ".join(keys[:4]) or "our piece", 50), "kind": (kind.group(1).lower() if kind else "piece"),
             "state": "open", "created": now, "touched": now, "keys": keys, "lines": [], "looks": []}
        self.state["topics"].append(t)
        self.state["topics"] = self.state["topics"][-CAPS["topics"]:]
        self.state["active"] = t["id"]
        return t

    def _add(self, t: dict, who: str, text: str, speaker: str | None = None) -> None:
        text = _clip(_strip_cues(text), CAPS["line_chars"])
        if not text:
            return
        t["lines"].append({"who": who if who == "echo" else (speaker or "user"), "text": text})
        if len(t["lines"]) > CAPS["lines"]:      # keep the beginning (what it IS) and the recent turns
            t["lines"] = t["lines"][:2] + t["lines"][-(CAPS["lines"] - 2):]
        for w in _words(text)[:6]:               # the piece's own vocabulary grows (lighthouse, keeper, fog …)
            if w not in t["keys"] and len(t["keys"]) < CAPS["keys"] * 2:
                t["keys"].append(w)
        self.last_used = t["id"]

    def _match(self, text: str) -> dict | None:
        """The open or paused piece that this message is about (names its words, or says 'our story')."""
        now = self.now()
        words = set(_words(text))
        best, score = None, 0
        for t in self.state["topics"]:
            if t.get("state") == "done":
                continue
            overlap = len(words & set(t["keys"][: CAPS["keys"]]))
            s = overlap + (1 if CONTINUE.search(text) and t["id"] == self.state.get("active") else 0)
            if CONTINUE.search(text) and t.get("kind") in text.lower():
                s += 2
            if s > score and (overlap >= 2 or (overlap >= 1 and CONTINUE.search(text))
                              or (CONTINUE.search(text) and now - t.get("touched", 0) < STALE_S)):
                best, score = t, s
        return best

    # ---- what the model reads
    def note(self) -> str | None:
        t = self.active()
        if t is None or self.mode != "on" or not self.on_topic:
            return None
        if self.now() - t.get("touched", 0) > STALE_S:
            return None
        ls = [f"- {'Echo' if l['who'] == 'echo' else l['who']}: {_clip(l['text'], 200)}" for l in t["lines"]]
        while len(ls) > 4 and sum(len(x) + 1 for x in ls) > NOTE_CHARS - 500:    # too long: drop from the middle, never the newest
            del ls[2]
        lines = "\n".join(ls)
        looks = "".join(f"\n- A picture shown for it{(' (' + k['label'] + ')') if k.get('label') else ''}: {k['text']}" for k in t.get("looks", []))
        note = (f"[Open {t['kind']} the owner and you are making together: \"{t['title']}\". What has been said and made so far:\n{lines}{looks}\n"
                f"This is a made-up story, not something that happened: a person, pet or place in it is a character, never a real fact about him or his family. "
                f"If he asks to remember it or continue it, continue THIS one from where it stopped. Do not start a different one, "
                f"and do not recite facts about it instead of telling it. Names, places and objects in it are the ones above.]")
        return note[:NOTE_CHARS]

    def story_turn(self) -> bool:
        """This turn belongs to the open piece (so a look-up for it is background, and the story note must stay in front of the model)."""
        return self.mode == "on" and self.on_topic and self.active() is not None

    def lookup_hint(self) -> str | None:
        return LOOKUP_HINT if self.story_turn() else None

    def resume_hint(self) -> str | None:
        """A plain question asked while a piece is open and fresh: answer it, then offer to carry on."""
        t = self.active()
        if self.mode != "on" or self.on_topic or t is None or self.now() - t.get("touched", 0) > RECENT_S * 4:
            return None
        if t.get("offered") or self._plain_work:
            return None                  # offered once already, or it is a sum/look-up: no second nudge (he gets fixated on it)
        t["offered"] = True
        self._save()
        return RESUME_HINT

    def keep_out_hint(self) -> str | None:
        """A turn that is not the story, while a piece is open: the answer stays free of it."""
        t = self.active()
        if self.mode != "on" or self.on_topic or t is None or self.now() - t.get("touched", 0) > STALE_S:
            return None
        return KEEP_OUT_HINT

    def report(self) -> dict:
        return {"mode": self.mode, "active": self.state.get("active"), "topics": [
            {k: t.get(k) for k in ("id", "title", "kind", "state", "touched")} | {"lines": len(t["lines"]), "looks": len(t.get("looks", []))}
            for t in self.state["topics"]]}
