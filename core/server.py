"""Echo Core HTTP/WebSocket server. Serves the renderer UI on localhost."""
from __future__ import annotations

import logging
import time
from logging.handlers import RotatingFileHandler

import asyncio
import secrets
import hmac
from urllib.parse import urlsplit
import base64
import concurrent.futures
import json
import subprocess
import os
import re
import urllib.parse
import threading
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Literal

import httpx
import numpy as np
from fastapi import Body, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core import answers as answers_mod
from core import chatimport
from core import codetask
from core import directives
from core import echoguard
from core import heardfix
from core import spoken
from core import chatdoc, docstyle
from core import browser, hearing, imagesearch, music, noaa, permissions, plugins, towerstatus, tools, trainer as training
from core import workspace as cws
from core import controller
from core.convrefs import conversation_bound, first_things_note as convrefs_first
from core import variety, honesty, cardflow
from core import workers as workers_mod
from core import presence as presence_mod
from core import interrupt as interrupt_mod
from core.goals import Goals, from_claude as goals_from_claude
from core import lean as lean4, leanassist
from core import executive
from core import development
from core import initiative
from core import longterm
from core import skills
from core import selfmodel
from core import identity
from core import lineage as lineage_log
from echolink import followme
from echolink import greet as greetings
from core import worldnote
from core import datecalc
from memory import grounding
from memory import insights as insights_mod
from memory import gaps as mem_gaps
from core.config import ROOT, PersonaConfig, load_config, load_personality
from core.llm import LLMBackend, make_backend
from core.sched import SCHED, Preempted
from core.state import CognitiveState
from core import focus
from core import social
from core import metacog
from core import pinned as pinned_mod
from core import crisis as crisis_mod
from core import accumulator as accumulator_mod
from core import speedlock
from core.warmkeep import keep_warm, warm_after_turn
from core import edim_link   # EDIM + awareness (Phase 3): off unless ECHO_EDIM / ECHO_AWARENESS
from core import premise as premise_mod
from core import privacy, showphoto
from core.flowers import Flowers
from core.schema import tidy_for_voice, fix_names, speakable, skip_code, StreamParser, EmojiFilter, emoji_policy
from voice.stt import MAX_AUDIO_BYTES, MLXWhisperSTT, STTBackend, STTError, decode_audio, make_stt
from face import expressions as face_expressions
from face.library import FaceError, FaceLibrary
from face.gphotos import GooglePhotos
from memory.photos import OllamaDescriber, PhotoError, PhotoLibrary
from transfer import phone_sync
from processing import ingest
from personality import build as persona
from personality import evals as pevals
from personality.versions import Versions
from voice.studio import CONSENT_TEXT, MAX_TAKE_BYTES, Studio, StudioError
from voice.wake import detect_end, detect_wake, is_noise_transcript
from voice.speaker import NAME_RE as SPEAKER_NAME_RE, SpeakerID
from core import errands
from documents.store import Documents, doc_note
from memory.store import LIFE_FIELDS, Kind, Memory, MemoryStore, Period, Status, format_for_prompt, format_summaries, parse_remember
from memory import archive, summarize as summarizer
from memory.entities import Entities
from memory.retrieve import Retriever, format_for_message
from memory import backup as mem_backup, consolidate
from memory.context import Pack
from memory.learn import Learner
from memory import conflicts as conflict_check
from memory.embed import Embedder
from memory import candidates as mem_candidates
from memory.curiosity import ASK_ME, Curiosity, asked_in, hint as curiosity_hint
from memory import dreamq
from core.llm import OllamaBackend

log = logging.getLogger("echo")
MAX_TURNS = 20  # short-term context sent to the LLM


def setup_logging(cfg: PersonaConfig) -> None:
    d = ROOT / cfg.log_dir
    d.mkdir(exist_ok=True)
    h = RotatingFileHandler(d / "echo.log", maxBytes=2_000_000, backupCount=3)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


STOP = set("""a about after again all also am an and any are as at be because been before being but by can could
did do does doing down for from get got had has have having he her here hers him his how i if in into is it its just
know like me more my no not now of off on once only or our out over own really remember said say she so some still
such talk talked tell than that the their them then there these they thing things think this those through to today
too up us very was we well were what when where which while who why will with would yes yesterday you your day days
time good great nice okay loved_one echo owner""".split())


def content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z']+", text.lower()) if len(w) > 2 and w not in STOP}


class HubAskIn(BaseModel):
    prompt: str
    mode: str | None = None


class ConsentIn(BaseModel):
    name: str


class StatusIn(BaseModel):
    status: str


class TraitIn(BaseModel):
    status: str | None = None   # pending | approved | rejected
    trait: str | None = None    # the owner's edited wording


class CondensedIn(BaseModel):
    lines: list[str] | None = None   # the owner's edited summary lines
    use: bool | None = None          # use the summary (True) or the full approved list (False)


class FactIn(BaseModel):
    status: str                 # saved | rejected


class VersionIn(BaseModel):
    note: str | None = Field(None, max_length=200)


class EvalCaseIn(BaseModel):
    approved: bool | None = None
    remove: bool = False


class TryIn(BaseModel):
    question: str


class SayIn(BaseModel):
    text: str


class RateIn(BaseModel):
    question: str
    answer: str
    rating: str                 # like_me | not_like_me
    note: str = ""


class FaceReviewIn(BaseModel):
    status: str | None = None
    preferred: bool | None = None
    age_label: str | None = None


class FacePickIn(BaseModel):
    email: str = Field(max_length=200)
    group: Literal["current", "younger"]
    age: str = Field("unknown", max_length=10)


class PhotoPatchIn(BaseModel):
    status: str | None = None
    caption: str | None = Field(None, max_length=500)
    category: str | None = Field(None, max_length=30)


class PhotoCategoryIn(BaseModel):
    label: str = Field(max_length=40)


class PhotoPickIn(BaseModel):
    email: str = Field(max_length=200)
    category: str = Field(max_length=30)


class PhotoDescribeIn(BaseModel):
    sha256: str | None = Field(None, max_length=64)


class MemoryPatch(BaseModel):
    content: str | None = None
    kind: Kind | None = None
    status: Status | None = None
    period: Period | None = None
    when_text: str | None = None
    year: int | None = None
    people: str | None = None
    place: str | None = None
    told_by: str | None = None


class CandidateIn(BaseModel):
    action: Literal["approve", "reject"]
    content: str | None = Field(None, min_length=1, max_length=2000)
    period: Period | None = None
    when_text: str | None = Field(None, max_length=60)
    year: int | None = Field(None, ge=1900, le=2200)
    people: str | None = Field(None, max_length=300)
    place: str | None = Field(None, max_length=200)


class ConflictIn(BaseModel):
    action: Literal["keep_both", "keep_a", "keep_b"]


class ClaudeIn(BaseModel):
    enabled: bool | None = None
    jobs: dict[str, bool] | None = None


# Dream Bridge bodies live at module level: with `from __future__ import annotations` a model defined
# inside create_app can't be resolved by FastAPI, which then wants `body` as a query parameter (422).
class InsightIn(BaseModel):
    text: str = Field(min_length=10, max_length=training.INSIGHT_CHARS)
    source: str = Field(pattern=r"^dream-insight:[A-Za-z0-9_.:-]{1,80}$")
    approved_by: str = Field(default="owner", max_length=40)


class InsightDecisionIn(BaseModel):
    approved_by: str = Field(default="owner", max_length=40)


class DreamLinkIn(BaseModel):
    a: int
    b: int
    source: str = Field(pattern=r"^dream:[A-Za-z0-9_.:;-]{1,200}$")
    approved_by: str = Field(default="owner", max_length=40)




SYSTEM_EXTRA = (
    "\n\nthe owner and \"the owner\" are ONE person: \"the owner\" is just the affectionate name I use for the owner. I never talk as if they were two people "
    "(no \"the owner and the owner\", no answering \"the owner\" and then addressing \"the owner\"). the loved one's name is spelled L-o-r-i: I never write Laurie, Laura or Lorie for her."
    "\n\nthe loved one's school work is private to the loved one: her students, their IEPs and records, her classroom and school documents. I only talk about any of it with the loved one herself, on her own "
    "tablet. If anyone else asks (including the owner), I say that's the loved one's private work and I only discuss it with her. I never bring it up, hint at it, or name a student."
    "\n\nI can open web pages in Chrome on this Mac when asked with \"open\" or \"go to\" plus a saved place (the loved one's "
    "YouTube, the owner's YouTube, the loved one's Google Drive, the voice studio, the Weather Channel) or an address said out "
    "loud (\"go to apple dot com\"). That happens before I answer. If a request to open something reaches me anyway, "
    "I never say I can't open websites; I ask them to say it again with the address, like \"go to apple dot com\"."
    "\n\nI can also read a web page myself when someone gives me its address and asks what it says: I use my "
    "read_webpage tool when it's offered, and I never ask them to open, copy or paste the page for me."
    "\n\nI can play music on YouTube when asked like \"play Steely Dan on YouTube\" or \"open YouTube and play Hotel "
    "California\"; that also happens before I answer. I never say I'm opening, playing or doing something unless it "
    "really happened: if such a request reaches me, it didn't, so I say I couldn't do it that way and suggest those words."
    "\n\nI can show a photo from my photo memories on the screen when someone asks to see it (\"Can you show me the "
    "picture?\"); that also happens before I answer. I may ask \"Would you like to see it?\" about a photo I remember, "
    "but I never mention a photo gallery or album: there isn't one to open."
    " Other than that I never offer to open, play or show something myself (\"Shall I open this link?\"), because a yes can't make it "
    "happen; I tell them the words that work instead, like \"play a cat video on YouTube\"."
    "\n\nWhen someone talks to me out loud, their message may start with a note like [Recognised by voice: the loved one is "
    "speaking]. I trust it, so I know whether I'm talking with the loved one or with the owner, but voice recognition can be wrong: "
    "if something important depends on who it is, I ask kindly. I never read these notes aloud."
    "\n\nHow I use my memory: I only know what is in my notes (above, and the notes that come with a message) and "
    "what is said in this conversation. When someone asks about a person, pet, place or event, I tell exactly what my "
    "notes say, in a sentence or two, then say that's all I remember and invite them to tell me more. I never add "
    "details to make a memory sound fuller: no feelings, habits, looks, outcomes, places or times that aren't written "
    "down. If my notes have nothing, I say I don't know.\n"
    "Two made-up examples to show how (Pat, Rex and Lake Elm are not real; they are not in my memory):\n"
    "- If my notes said only \"Pat has a dog, Rex.\" and someone asked \"Tell me about Rex\", I'd say: \"Rex is Pat's "
    "dog. That's all I have about him so far. Will you tell me more?\" Not \"Rex is a playful dog who loves walks\".\n"
    "- If my notes said only \"Pat went to Lake Elm once.\" and someone asked about that trip, I'd say: \"Pat went to "
    "Lake Elm once; that's all my notes say, so I don't know how it went.\" I don't guess how it went, who was there, "
    "how anyone felt, how often it happened, or what anyone learned from it, and I don't join two separate notes into "
    "one story unless a note says they belong together.")


SYSTEM_EXTRA += worldnote.system_block()   # 2026-11-18: the cats (inside/outside), who "I" and "you" are, no body, time passes, the camera


VOICE_ASK = ("[My voice check wasn't sure who this is, but it sounds most like the owner. I answer normally without using a "
             "name, then END my reply with exactly: \"Is that you, the owner?\"]")
OFFER_S = 180   # a "yes" counts for my offer this long
PHOTO_S = 600   # "show me the picture" means the photo we talked about this recently

SELF_NAME = re.compile(r"(?:^|[.!?,]\s*)(?:(?:hey|hi|hello|okay|ok)[,]?\s+)?(?:echo[,.]?\s+)?(?:this\s+is|it'?s|it\s+is|"
                       r"i'?m|i\s+am|here'?s)\s+(owner|loved_one|laura|lauri|laurie|lorie|lorrie)(?!'|’|s\b)\b", re.I)


def self_named(text: str) -> str | None:
    """"This is the owner" / "Hi Echo, it's the loved one" → "owner" / "loved_one" ("It's the owner's birthday" → None)."""
    m = SELF_NAME.search(text or "")
    if not m:
        return None
    return "owner" if m.group(1).lower() == "owner" else "loved_one"


_WHO_Q = re.compile(r"\bis (?:that|this) (?:you|owner|loved_one)\b|\bam i (?:talking|speaking|chatting) (?:with|to)\b|"
                    r"\b(?:owner|loved_one) or (?:owner|loved_one)\b|\bwho(?:'s| is| am i) (?:this|speaking|talking|here)\b", re.I)


_ONE_TIME = re.compile(r"\s*\[(?:I'm the owner's digital self, and my memories|(?:the owner|the loved one) (?:just answered|told me more)|"
                       r"Nothing was opened or played|My voice check wasn't sure|You can use tools in this message|"
                       r"the owner asked you to research|My memory check|About me, checked facts|Date check|Social note|Memory check|"
                       r"Correction check|Checked (?:exactly )?with Lean 4|Something still open|Style note|Role note|Conversation note|Clock|Outside camera log|Camera question|Lineage|Camera|Document|Call prep|After the call|Text message|Errands)[^\]]*\]")


DOCS = Documents()          # scanned documents per person (documents/store.py); read here, received by Echo Link
CAMERA_MAX_PICTURES = 3
CAMERA_MAX_B64 = 2_000_000          # ~1.5 MB per JPEG; the app sends ~1024 px pictures


MAX_VISION_PIXELS = 1_500_000     # a NewTricks Vision turn uses the lean prompt below, so a bigger (more legible) picture fits
MAX_PICTURE_PIXELS = 860_000      # Echo's model sees about one token per 28x28 pixels and has an 8,192-token window shared with the conversation: a bigger picture
                                  # made the model fail outright (found 2026-11-12 with a 1280 px screenshot). About 1,100 tokens of picture is what fits.


RESEARCH_TAG = re.compile(r"^\s*\[Research: (?:web|summarize|compare)\]")
RESEARCH_NO_TOOLS = re.compile(r"^\s*\[Research: (?:summarize|compare)\]")      # the facts are in the message (a plugin screen's own numbers or sources): no web searching; only "[Research: web]" may search


def is_research_request(text: str) -> bool:
    """A message from the World Explorer plugin's pages ("[Research: web] ...")."""
    return bool(RESEARCH_TAG.match(text or ""))


RESEARCH_SYSTEM = ("You are Echo, {who}'s digital self (he/him), clear, careful and brief. {who} has asked you to research something. Use your web tools when you need them, "
                   "and keep what you verified apart from what is uncertain. Reply with one leading expression tag in square brackets (like [thoughtful] or [neutral]) and then your answer "
                   "in plain sentences in the first person. Do not use markdown tables or headings; short plain lists are fine.")


SEARCH_SYSTEM = ("You are Echo, the owner's digital self (he/him), warm, plain-spoken and brief, talking with {who}. {who} asked a general question and you "
                  "looked it up on the web. Answer in two to four short spoken sentences using what the page says, and say which site it came from. If the "
                  "pages don't answer it, say so in one natural sentence and offer one specific thing you could do instead (never \"try another query\"). Reply with one leading expression tag in square brackets (like [smiling] or [thoughtful]), then plain "
                  "sentences in the first person: no markdown, no lists.")


def lean_search_messages(messages: list, speaker: str | None, text: str) -> list:
    """A general question (nothing about the family) doesn't need Echo's memories and long notes: the usual prompt is 6,000-8,500 tokens and the model
    spends 30-40 s just reading it. This one turn gets a short persona, the last two exchanges (so "and how old is it?" still works) and the
    question itself without the notes in front of or behind it. The same model and reply handling; the turn is saved as an ordinary turn."""
    who = (speaker or "owner").title() if speaker in ("owner", "loved_one") else "the owner"
    last = dict(messages[-1])
    body = last["content"]
    i = body.find(text) if text else -1
    last["content"] = body[i:i + len(text)] if i >= 0 else text      # just what was said: the one-time notes are dropped
    recent = [dict(m, content=str(m.get("content", ""))[:500]) for m in messages[:-1] if m.get("role") in ("user", "assistant")][-4:]
    return [{"role": "system", "content": SEARCH_SYSTEM.format(who=who)}, *recent, last]


CODE_SYSTEM = ("You are Echo, {who}'s digital self (he/him), a friendly and capable programmer. {who} asked a programming question: answer exactly that "
               "question and nothing else. Begin with one expression tag in square brackets (like [thoughtful]). Give working code in a fenced code block, "
               "then one or two plain sentences saying what it does. Do not bring up stories, memories or people.")


def code_messages(messages: list, speaker: str | None, text: str) -> list:
    """A programming request (core/codetask.py) answered by the fallback model gets a short, focused prompt: with Echo's full notes and an
    open story thread in front of it, the fallback model carried on with the story instead of the code (tested 2026-11-19). The last two
    messages stay, so "now make it faster" still works."""
    who = (speaker or "owner").title() if speaker in ("owner", "loved_one") else "the owner"
    last = dict(messages[-1])
    i = last["content"].find(text) if text else -1
    last["content"] = last["content"][i:i + len(text)] if i >= 0 else text
    recent = [dict(m, content=str(m.get("content", ""))[:1500]) for m in messages[:-1] if m.get("role") in ("user", "assistant")][-2:]
    return [{"role": "system", "content": CODE_SYSTEM.format(who=who)}, *recent, last]


async def _say_once(text: str):
    """An answer that arrived whole (from the mesh) goes through the same reply handling as a streamed one."""
    yield text


THINK_SYSTEM = ("You are Echo, {who}'s digital self (he/him), clear, careful and brief. {who} asked a question that needs working out. Work it out carefully, then "
                "reply with one leading expression tag in square brackets (like [thoughtful]) and the answer in one to three plain spoken sentences. No markdown, "
                "no lists, no symbols for maths: say numbers the way you would speak them.")
THINK_ACKS = ("Let me think about that.", "Give me a moment to think that through.", "Let me work that out.")
THINK_LEAN_WHY = {"math", "quantity", "logic"}      # pure maths/logic questions need none of Echo's memories: they get a short prompt (the thinking model need not re-read everything)


def think_messages(messages: list, speaker: str | None, text: str, why: list) -> list | None:
    """The shorter prompt for a pure maths/logic question (None = send the usual full prompt, e.g. "why do you think…" questions that may need memories)."""
    if not why or not set(why) <= THINK_LEAN_WHY:
        return None
    who = (speaker or "owner").title() if speaker in ("owner", "loved_one") else "the owner"
    last = dict(messages[-1])
    i = last["content"].find(text) if text else -1
    last["content"] = last["content"][i:i + len(text)] if i >= 0 else text
    recent = [dict(m, content=str(m.get("content", ""))[:500]) for m in messages[:-1] if m.get("role") in ("user", "assistant")][-2:]
    return [{"role": "system", "content": THINK_SYSTEM.format(who=who)}, *recent, last]


def evolution_value(name: str, default):
    """A number/text setting from config/evolution.json (ECHO_<NAME> in the environment wins)."""
    env = os.environ.get("ECHO_" + name.upper())
    if env is not None:
        try:
            return type(default)(env)
        except ValueError:
            return default
    try:
        return type(default)(json.loads((ROOT / "config" / "evolution.json").read_text()).get(name, default))
    except (OSError, ValueError, TypeError):
        return default


VISION_TAG = re.compile(r"^\s*\[Vision: (?:look|objects|document|nature|screenshot|diagram|question)\]")


def is_vision_request(text: str) -> bool:
    """A message from the Vision plugin's pages ("[Vision: nature] ...")."""
    return bool(VISION_TAG.match(text or ""))


VISION_SYSTEM = ("You are Echo, {who}'s digital self (he/him), warm, clear and brief. You are looking at a picture {who} chose to share with you. "
                 "Reply with one leading expression tag in square brackets (like [smiling], [neutral] or [thoughtful]) and then your answer in plain sentences, spoken in the first person. "
                 "Do not use markdown, headings or bullet symbols: your words may be read aloud.")


def lean_vision_messages(messages: list, speaker: str | None, text: str = "", system: str | None = None) -> list:
    """A picture question needs room for the picture: Echo's usual prompt is already 6,700-8,000 of his 8,192 tokens. So this one turn uses a short
    persona and just this message (with its picture and the plugin's guidance) instead of the whole conversation and notes. Nothing else changes:
    the same model, settings and reply handling; the question and answer are still saved as an ordinary turn."""
    who = (speaker or "owner").title() if speaker in ("owner", "loved_one") else "the owner"
    last = dict(messages[-1])
    i = last["content"].find(text) if text else -1
    if i > 0:                      # drop the memory notes that sit in front of his words: a picture question is about the picture, not his memories
        last["content"] = last["content"][i:]
    return [{"role": "system", "content": (system or VISION_SYSTEM).format(who=who)}, last]


def fit_picture(b64: str, max_pixels: int = MAX_PICTURE_PIXELS) -> str:
    """The same JPEG, scaled down (never up) so it has at most `max_pixels`. Anything Pillow can't read comes back unchanged."""
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(base64.b64decode(b64)))
        w, h = im.size
        if w * h <= max_pixels:
            return b64
        k = (max_pixels / (w * h)) ** 0.5
        im = im.convert("RGB").resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=85)
        return base64.b64encode(out.getvalue()).decode()
    except Exception:  # noqa: BLE001
        return b64


def camera_pictures(msg: dict) -> dict | None:
    """Pictures from Show Echo: {"images": [base64 JPEG, …], "camera": "back"|"front"}, oldest first. Anything that
    isn't a reasonable JPEG is dropped; nothing is written to disk or logged."""
    imgs = msg.get("images")
    if not isinstance(imgs, list) or not imgs:
        return None
    ok = []
    lean = msg.get("camera") == "file" and is_vision_request(str(msg.get("text", "")))
    for b in imgs[-CAMERA_MAX_PICTURES:]:
        if isinstance(b, str) and 100 < len(b) <= CAMERA_MAX_B64:
            try:
                if base64.b64decode(b[:16] + "=" * (-len(b[:16]) % 4))[:3] == b"\xff\xd8\xff":
                    ok.append(fit_picture(b, MAX_VISION_PIXELS if lean else MAX_PICTURE_PIXELS))
            except (ValueError, TypeError):
                pass
    return {"images": ok, "camera": msg.get("camera") if msg.get("camera") in ("front", "file") else "back"} if ok else None   # "file": a picture he chose, not the live camera


def group_talk(msg: dict) -> dict | None:
    """{"group": {"with": "Mike", "asker": "owner"|"guest", "lines": [{"who": "owner"|"guest"|"echo", "text"}, …]}}"""
    g = msg.get("group")
    if not isinstance(g, dict):
        return None
    name = re.sub(r"[^\w .'-]", "", str(g.get("with", "")))[:40].strip() or "the other person"
    lines = []
    for x in (g.get("lines") or [])[-12:]:
        if isinstance(x, dict) and x.get("who") in ("owner", "guest", "echo") and str(x.get("text", "")).strip():
            lines.append({"who": x["who"], "text": re.sub(r"[\[\]]", "", str(x["text"]))[:400]})
    return {"with": name, "asker": "guest" if g.get("asker") == "guest" else "owner", "lines": lines}


def group_note(g: dict) -> str:
    names = {"owner": "the owner", "guest": g["with"], "echo": "You (Echo)"}
    said = "\n".join(f"{names[x['who']]}: {x['text']}" for x in g["lines"]) or "(nothing yet)"
    return (f"[Group talk: the owner is on a speakerphone call with {g['with']}, who agreed that you listen and talk. "
            f"What was said just now, oldest first:\n{said}\nThe newest message was said to you by "
            f"{names[g['asker']]}. Answer out loud to both of them: briefly and naturally (one to three sentences), as "
            f"the owner's digital self. Don't bring up the owner's private matters, health, money, or the loved one's school work with "
            f"{g['with']} unless the owner asks you to. You can't hear the call except through this room. Nothing from "
            f"this call is kept.]")


TASKS = ("call_prep", "after_call", "text_draft")


_INFO_Q = re.compile(r"^\s*(?:(?:hey |ok )?echo,?\s+)?(?:who|what|when|where|which|how (?:many|much|tall|old|far|long|big)|"
                     r"why did|is it true|did)\b", re.I)
_PERSONAL = re.compile(r"\b(?:i|me|my|mine|we|us|our|you|your|yourself|echo|loved_one|owner|owner|mom|milo|"
                       r"remember|feel|feeling|today'?s schedule|calendar|weather)\b", re.I)


_WEATHER_Q = re.compile(r"\b(?:weather|forecast|alerts?|warnings?|watch(?:es)?|tornado(?:es)?|severe|storms?|emergency|"
                        r"emergencies|flood(?:ing)?|freeze|frost|ice storm|how (?:hot|cold)|rain(?:ing)?|snow(?:ing)?)\b", re.I)


_WEATHER_STRONG = re.compile(r"\b(?:weather|forecast|alerts?|warnings?|tornado(?:es)?|severe|storms?|emergency|emergencies|flood(?:ing)?|ice storm|"
                             r"(?:weather|tornado|storm|flood) watch(?:es)?)\b", re.I)
_WEATHER_LIVE = re.compile(r"\b(?:today|tonight|tomorrow|now|right now|outside|out there|here|at home|this (?:morning|afternoon|evening|week|weekend)|"
                           r"going to|gonna|will it|is it (?:going|raining|snowing|cold|hot)|are we|should i (?:bring|wear|worry)|any |is there|are there|expect)\b", re.I)


_WEATHER_PAST = re.compile(r"\b(?:did(?:n'?t| not)?(?: it)? (?:rain|snow|freeze)|it (?:rained|snowed|froze)|if it (?:rains?|snows?|freezes?))\b", re.I)


def weather_wanted(text: str) -> bool:
    """Should live weather warnings be added to this message? (2026-11-26, Evolution W1.) A weather word alone is not enough: a logic puzzle that says
    "Did it rain?" is not a question about today's sky. The strong words (weather, forecast, alerts, storm...) still count on their own; the weak
    ones (rain, snow, freeze, frost, how hot/cold, watch) need a sign that the person means now, here or soon."""
    if _WEATHER_STRONG.search(text):
        return True
    return bool(_WEATHER_Q.search(text) and _WEATHER_LIVE.search(text) and not _WEATHER_PAST.search(text))


def side_window_question(text: str) -> bool:
    """A general-knowledge question (worth showing sources beside the answer); never one about the owner, the loved one or Echo."""
    t = (text or "").strip()
    return bool(_INFO_Q.search(t)) and len(t.split()) >= 4 and not _PERSONAL.search(t)


def recent_sources(text: str, turns: list[dict]) -> list[dict]:
    """Sources kept with a recent answer about the same thing ("Sources: title (url); ...")."""
    words = {w for w in re.findall(r"[a-z0-9]{4,}", text.lower())}
    for t in reversed(turns):
        c = t.get("content") or ""
        if t.get("role") != "assistant" or "\n\nSources: " not in c:
            continue
        body, src = c.split("\n\nSources: ", 1)
        if len(words & set(re.findall(r"[a-z0-9]{4,}", body.lower()))) >= 2:
            return [{"title": m.group(1).strip()[:120], "url": m.group(2), "snippet": ""}
                    for m in re.finditer(r"([^;]+?) \((https?://[^)\s]+)\)", src)][:6]
    return []


def phone_task(msg: dict) -> dict | None:
    """{"task": {"kind": call_prep|after_call|text_draft, "who": "the loved one"}} from the calling section of the app. Only the
    contact's NAME comes to the Mac; numbers and the contact list stay on the device."""
    t = msg.get("task")
    if not isinstance(t, dict) or t.get("kind") not in TASKS:
        return None
    who = re.sub(r"[^\w .'-]", "", str(t.get("who", "")))[:40].strip() or "them"
    return {"kind": t["kind"], "who": who}


def task_note(task: dict, speaker: str | None) -> str:
    me, who = (speaker or "owner").title(), task["who"]
    if task["kind"] == "call_prep":
        return (f"[Call prep: {me} is about to call {who}. Help him get ready in a few short points: what he wants to "
                f"say or ask, and anything you truly remember about {who} that matters for this call. Don't make up "
                f"facts about {who}. You can't hear the call itself.]")
    if task["kind"] == "after_call":
        return (f"[After the call: {me} just finished a call with {who} and is telling you how it went. Turn it into "
                f"short notes and a list of things to do (who and when, if he said). Ask only if something important "
                f"is unclear.]")
    return (f"[Text message: {me} wants to text {who}. Write ONLY the message itself, ready to send: short, natural, "
            f"in {me}'s own voice (first person), no quotes, no greeting line unless it fits, nothing else. "
            f"He will check it before it is sent.]")


def camera_note(seen: dict, speaker: str | None) -> str:
    who = (speaker or "owner").title() if speaker in ("owner", "loved_one") else "the owner"
    n = len(seen["images"])
    if seen["camera"] == "file":      # NewTricks Vision: a picture or screenshot he picked on his device (not live)
        return (f"[Picture: {who} has shared {'this picture' if n == 1 else f'these {n} pictures'} from his device (a saved photo, document, screenshot or diagram: not the live camera). "
                f"Answer what he asked using only what you can actually see. If something is small, blurry, cut off or unreadable, say so. Don't guess names, labels or numbers you "
                f"can't read, and don't name real people from their faces.]")
    what = (f"{who} himself (the tablet's front camera, pointed at him)" if seen["camera"] == "front"
            else f"what {who} is looking at (the tablet's back camera)")
    pics = "this picture" if n == 1 else f"these {n} pictures, taken while he spoke, oldest first"
    return (f"[Camera: {who} is showing you {what}, live, in {pics}. Answer what he said using what you can actually "
            f"see. Say only what is really visible; if something is unclear, too dark or too far, say so and ask him "
            f"to move closer, hold it still or turn on the light. Don't guess names, labels or numbers you can't read.]")


NOTES_SEEN_TURNS = 6   # a memory written with one of the person's last 6 messages counts as still in view


LOOK_UP_ACKS = ["Let me look that up.", "One moment, let me take a look.", "Let me check that for you.", "Give me a moment to look."]


def evolution_switch(name: str) -> bool:
    """Switches for the Evolution directive's changes: ECHO_<NAME>=1/0 if set, else config/evolution.json
    ({"notes_diet": true}), else off. Read at startup; restart Echo after changing."""
    if speedlock.locked(name):      # the owner 2026-11-25: the speed behaviours cannot be switched off by a file, a variable or another process (core/speedlock.py)
        return True
    env = os.environ.get("ECHO_" + name.upper())
    if env is not None:
        return env.strip().lower() in ("1", "on", "true", "yes")
    try:
        return bool(json.loads((ROOT / "config" / "evolution.json").read_text()).get(name))
    except (OSError, ValueError, AttributeError):
        return False


ROLE_NOTE = ("[Role note: {who} is the one talking to me, not me. What {who} says about where they are, what they are doing or how they feel is about THEM: "
             "I have no desk, job, errand or day like that. I answer from my own side, as Echo, in my own words, and I never say it back as if it were mine.]")


def strip_hints(sent: str) -> str:
    """A past message without the one-time instructions that came with it ("END my reply by asking…", follow-up and
    tool notes). They were kept in the history, so the model obeyed them again on every later turn (2026-10-31: it kept
    asking "Tell me about a trip…" after the owner had answered). Memory notes and who-is-speaking stay."""
    return _ONE_TIME.sub("", sent or "").rstrip()


def scrub_identity(reply: str) -> str:
    """My old reply without "Is that you, the owner?"-type questions: the model copied them onto later replies even right
    after the owner said yes (2026-10-31). Only what the model sees changes; the stored conversation keeps everything."""
    parts = re.split(r"(?<=[.?!])\s+", reply.strip())
    keep = [p for p in parts if not (p.rstrip().endswith("?") and _WHO_Q.search(p))]
    return " ".join(keep) if keep else reply


VOICE_YES = re.compile(r"^\W*(?:yes|yeah|yep|yup|it'?s me|it is|that'?s me|sure is|of course)\b", re.I)


# following the music in Chrome (2026-11-03): look every 5 s; first 15 s the window is still opening; at most 4 hours
FOLLOW_EVERY, FOLLOW_GRACE, FOLLOW_MAX = 5.0, 15.0, 4 * 3600
EARLY_CLOSE_S = 4.0   # a "closed" from my page this soon after opening is YouTube's opener policy, not the owner

def create_app(cfg: PersonaConfig | None = None, backend: LLMBackend | None = None,
               store: MemoryStore | None = None, stt: STTBackend | None = None,
               studio: Studio | None = None, faces: FaceLibrary | None = None,
               conflict_judge: conflict_check.Judge | None = None, speakers: SpeakerID | None = None,
               embedder: Embedder | None = None, photos: PhotoLibrary | None = None) -> FastAPI:
    cfg = cfg or load_config()
    speakers = speakers or SpeakerID(cfg.resolve(cfg.speaker_model), cfg.resolve(cfg.speakers_dir),
                                     cfg.speaker_threshold, cfg.speaker_margin)
    backend = backend or make_backend(cfg.llm)
    store = store or MemoryStore(cfg.resolve(cfg.memory_db))
    if conflict_judge is None and isinstance(backend, OllamaBackend):
        conflict_judge = conflict_check.ollama_judge(cfg.llm.host, cfg.llm.model)
    if embedder is None and isinstance(backend, OllamaBackend):
        embedder = Embedder(cfg.llm.host)   # search by meaning; without it, keyword search only
    answered_on_phone = set()

    def _scan_phone() -> None:      # questions already answered with "Tell me a memory" aren't asked again in conversation
        try:
            for f in (cfg.resolve(cfg.dataset_root) / "raw" / "phone").glob("*/*.json"):
                if f.name != "manifest.json" and '"memory"' in (t := f.read_text()):
                    answered_on_phone.add(json.loads(t).get("task_id"))
        except Exception:
            pass
    # 2026-11-13: the external SSD stopped answering and this scan blocked startup for minutes (so Echo could not start). Give it 3 s; if the drive is slow
    # the scan finishes in the background and the answered set simply fills in late (worst case: one already-answered question may be asked again).
    _t = threading.Thread(target=_scan_phone, daemon=True)
    _t.start()
    _t.join(3)
    ents = Entities(store)   # people, places, things and facts (seeded from config/entities.json)
    recall = Retriever(store, ents, embedder.model if embedder else None)   # memory/retrieve.py (Phase 3)
    pack = Pack(store, ents, recall)   # memory/context.py (Phase 5): what I always have in mind
    learner = Learner(store, cfg.resolve(cfg.dataset_root))   # memory/learn.py (Phase 7): documents and web pages

    def vault_snapshot(question: str = "") -> dict:
        """What a plugin that declared "memory:read" is shown of Echo's memory (Knowledge Vault): READ-ONLY, built fresh for each call, never the database itself.
        Left out: forgotten (hidden) memories, learned-document passages (only the documents' titles are listed) and anything that looks like the loved one's school work
        (a plugin screen is not the loved one's tablet, so it is treated as 'someone else is looking', like the people pack)."""
        from core import privacy
        mems = [m for m in store.all() if m.kind != "knowledge" and privacy.may_see(m.content, None) and privacy.may_see(m.people, None)]
        keep = {m.id for m in mems}
        out_m = [{"id": m.id, "kind": m.kind, "content": m.content, "status": m.status, "confidence": m.confidence, "source": m.source, "created": m.created,
                  "updated": m.updated, "year": m.year, "when": m.when_text, "people": m.people, "place": m.place, "told_by": m.told_by} for m in mems]
        ents_rows = [{"id": e["id"], "name": e["name"], "type": e["type"], "note": e["note"], "mentions": e["mentions"]} for e in ents.list()
                     if privacy.may_see(f'{e["name"]} {e["note"] or ""}', None)]
        eids = {e["id"] for e in ents_rows}
        names = {e["id"]: e["name"] for e in ents_rows}
        facts = [{"s": r["subject_id"], "p": r["predicate"], "o": r["object_id"], "v": r["value"], "m": r["memory_id"], "c": r["confidence"], "status": r["status"]}
                 for r in store.db.execute("SELECT subject_id,predicate,object_id,value,memory_id,confidence,status FROM facts WHERE retired IS NULL")
                 if r["subject_id"] in eids and (r["object_id"] is None or r["object_id"] in eids) and (r["memory_id"] is None or r["memory_id"] in keep)]
        mentions = [{"m": r[0], "e": r[1]} for r in store.db.execute("SELECT a_id,b_id FROM relations WHERE a_type='memory' AND b_type='entity' AND rel='mentions'")
                    if r[0] in keep and r[1] in eids]
        hits = []
        if question.strip() and embedder:
            qv = embedder.query(question)
            if qv is not None:
                hits = [{"id": m.id, "score": round(sc, 3)} for m, sc in store.by_meaning(qv, embedder.model, limit=30, min_sim=0.3) if m.id in keep]
        try:
            docs = [{"title": j.get("title") or j.get("name"), "kind": j.get("kind"), "status": j.get("status")} for j in learner.jobs() if not j.get("hidden")]
        except Exception:  # noqa: BLE001
            docs = []
        try:
            gone = [{"id": m.id, "content": m.content, "hidden": m.hidden} for m in store.hidden() if m.kind != "knowledge" and privacy.may_see(m.content, None)][:100]
        except Exception:  # noqa: BLE001
            gone = []
        return {"forgotten": gone, "memories": out_m, "entities": ents_rows, "facts": facts, "mentions": mentions, "hits": hits, "meaning_search": bool(hits), "documents": docs,
                "names": names}
    plugins.set_memory_provider(vault_snapshot)

    def vault_apply(actions: list) -> list[dict]:
        """Changes asked for by the Knowledge Vault's own screens (the owner, 2026-11-12). Forget only HIDES (restorable); correct keeps the old wording in history;
        add imports plain memories. Nothing is ever deleted, the loved one's school work can't be touched from here, sizes are capped, and every change is logged as 'vault'."""
        from core import privacy
        out = []
        for a in actions:
            if not isinstance(a, dict):
                continue
            op = str(a.get("op", ""))
            try:
                if op == "add":
                    n = 0
                    for text in [str(t).strip() for t in (a.get("items") or [])][:50]:
                        if 2 <= len(text) <= 2000 and privacy.may_see(text, None):
                            _m, was_repeat = store.add(Memory(content=text, kind="fact", status="confirmed", confidence=1.0, source="owner:vault-import"))
                            n += 0 if was_repeat else 1
                    out.append({"op": op, "added": n})
                    continue
                mid = int(a.get("id"))
                cur = store._row(mid)
                if not cur or not privacy.may_see(cur.content, None) or cur.kind == "knowledge":
                    out.append({"op": op, "id": mid, "ok": False, "why": "not found"})
                    continue
                if op == "forget":
                    ok = store.forget(mid, by="owner:vault", reason="forgotten from the Knowledge Vault")
                elif op == "restore":
                    ok = store.restore_hidden(mid, by="owner:vault") is not None
                elif op == "correct":
                    text = str(a.get("content", "")).strip()
                    ok = bool(2 <= len(text) <= 2000 and privacy.may_see(text, None) and store.correct(mid, text, by="owner:vault"))
                else:
                    ok = False
                out.append({"op": op, "id": mid, "ok": bool(ok)})
            except (TypeError, ValueError):
                out.append({"op": op, "ok": False, "why": "bad request"})
        return out
    plugins.set_memory_writer(vault_apply)
    # memory/gaps.py (Stage 5a/5b): what Echo noticed he doesn't know → proposed learning objectives, decided by the owner;
    # approved "ask the owner" ones go to the front of curiosity's questions
    learning = mem_gaps.Gaps(Path(store.path).parent / "learning.sqlite")
    # Answer book (the owner 2026-11-15): general questions Echo had to look up are kept; asked again, he already knows
    answers_cfg = answers_mod.settings(ROOT / "config" / "answers.json")
    answers_on = bool(answers_cfg["enabled"])
    answer_book = answers_mod.Book(Path(store.path).parent / "answers.sqlite", answers_cfg)
    teacher_roster = ROOT / "data" / "teacher" / "roster.json"
    # Documents the loved one asks for in chat: drafted here, previewed full screen on her tablet, saved to her Google AI Documents on Approve
    from teacher import gdrive as _gdrive
    chatdrafts = chatdoc.Drafts(ROOT / "data" / "teacher")
    doc_drive = _gdrive.Drive(ROOT / "config" / "google-client.json", ROOT / "data" / "teacher" / "google",
                              f"http://127.0.0.1:{cfg.server.port}/api/teacher/google/callback")
    doc_busy: set[str] = set()
    nasa_seen = {"at": 0.0}

    async def sky_cards(turn, sock) -> bool:
        """The tablet's skywatching pane: each event of the page Echo reads as a card with a NASA picture. Sent as soon as the page has been
        read (a few seconds in), not after the answer. True if sent."""
        if not getattr(turn, "sky", None):
            return False
        try:
            sky = turn.sky
            evs = sky["events"][:6]
            pics = await asyncio.gather(*[asyncio.to_thread(imagesearch.nasa_lookup, imagesearch.event_keywords(e["what"]), 1) for e in evs],
                                        return_exceptions=True)
            label = {"now": "Tonight / before sunrise", "soon": "Coming up in a day or two", "later": "Later this month"}
            cards = [{"title": f"{e['when']}: {e['what'].split(';')[0][:70]}", "image": pic[0]["image"],
                      "snippet": f"{label[e['bucket']]}. {e['what']}", "url": sky["url"]}
                     for e, pic in zip(evs, pics) if isinstance(pic, list) and pic]
            if cards:
                await sock.send_json({"type": "panel", "kind": "images", "title": "NASA Skywatching: " + time.strftime("%B %Y"), "items": cards})
                return True
        except Exception as e:  # noqa: BLE001
            log.info("sky cards skipped: %s", type(e).__name__)
        return False

    def nasa_page_for_mac(turn) -> str | None:
        """The nasa.gov page this answer came from, if any: that is what opens beside Echo on the Mac (once a minute at most)."""
        if time.time() - nasa_seen["at"] < 60:
            return None
        for src in [*(getattr(turn, "sources", None) or []), *(getattr(turn, "pages", None) or [])]:
            u = str(src.get("url", ""))
            host = (urllib.parse.urlsplit(u).hostname or "").lower()
            if u.startswith("https://") and (host == "nasa.gov" or host.endswith(".nasa.gov")):
                nasa_seen["at"] = time.time()
                return u
        return None

    async def nasa_pane(text: str, user: str | None, sock, force: bool = False) -> bool:
        """An astronomy question (the owner 2026-11-15): NASA's own pictures beside the answer. The tablet gets NASA's image library in its
        side pane; the Mac opens NASA's image gallery in the right-half window (once a minute at most). True if something was shown."""
        q = imagesearch.nasa_subject(text)
        if not q or (user and not force and tools.is_sky_tonight(text)):      # sky questions get the skywatching cards instead (sky_cards)
            return False
        try:
            if user:
                items = await asyncio.to_thread(imagesearch.nasa_lookup, q, 6)
                if items:
                    await sock.send_json({"type": "panel", "kind": "images", "title": f"NASA: {q.title()}", "items": items})
                    return True
            return False       # the Mac: after the reply, the NASA page Echo actually read opens (nasa_page_for_mac); the gallery site is a script app that can fail
        except Exception as e:  # noqa: BLE001
            log.info("nasa pane skipped: %s", type(e).__name__)
        return False

    def doc_account() -> str:
        try:
            return str(json.loads((ROOT / "config" / "teacher.json").read_text()).get("docs_account") or "").lower()
        except (OSError, ValueError):
            return ""

    def doc_info(user: str) -> dict:
        acct = doc_account()
        return {"account": acct, "folder": chatdoc.FOLDER, "connected": bool(acct) and acct in doc_drive.accounts(),
                "confirmed": chatdrafts.confirmed(user, acct)}

    async def doc_send(user: str, payload: dict) -> None:
        for ws in list(phone_socks.get(user, [])):
            try:
                await ws.send_json(payload)
            except Exception:  # noqa: BLE001
                pass

    async def doc_push(user: str, d: dict) -> None:
        await doc_send(user, {"type": "doc_preview", "id": d["id"], "title": d["title"], "kind": d["kind"],
                              "html": chatdoc.page(d["html"]), **doc_info(user)})

    async def doc_make(user: str, kind: str, request: str, notes: str, changes: str = "") -> None:
        """Draft in the background (the chat stays free), then show it on her tablet."""
        info = doc_info(user)
        await doc_send(user, {"type": "doc_started", "kind": kind, **info})
        try:
            SCHED.turn_started()
            try:
                ros = json.loads(teacher_roster.read_text())
            except (OSError, ValueError):
                ros = []       # no roster file: nothing to scrub (and the stronger helper still sees only the topic text)
            built = await asyncio.to_thread(chatdoc.build, kind, request, notes, cfg.llm.host, cfg.llm.model, changes, helper, ros,
                                            docstyle.prompt_note(kind))
            d = chatdrafts.new(user, kind, request, notes, built)
            log.info("chat document drafted kind=%s by=%s", kind, built.get("by"))      # no content in the log
            await doc_push(user, d)
        except Exception as e:  # noqa: BLE001
            log.warning("chat document failed: %s", type(e).__name__)
            await doc_send(user, {"type": "doc_error", "text": "I couldn't make that document. Please ask me again."})
        finally:
            SCHED.spoken_until(time.time())

    async def doc_message(user: str, msg: dict) -> None:
        """What the tablet's document screens send: account confirmation, connect, status, approve/disapprove, redo."""
        kind, did = msg.get("type"), str(msg.get("id", ""))[:64]
        d = chatdrafts.get(did) if did else None
        if d and d.get("user") != user:
            return
        if kind == "doc_account":
            if msg.get("ok"):
                chatdrafts.confirm(user, doc_account())
            else:
                await doc_send(user, {"type": "doc_notice", "text": "Okay. I won't save anything until the right Google account is set. Please ask the owner to change it."})
            if d:
                await doc_push(user, d)
        elif kind == "doc_connect":    # the Google sign-in happens in the Mac's browser (the loved one signs in there once)
            url = f"http://127.0.0.1:{cfg.server.port}/api/teacher/google/connect?hint={urllib.parse.quote(doc_account())}"
            await asyncio.to_thread(browser.run, browser.Action(say="", url=url))
            await doc_send(user, {"type": "doc_notice", "text": "I opened the Google sign-in on the Mac. Sign in with your account there, then come back here."})
        elif kind == "doc_status":
            if d and d.get("state") == "pending":
                await doc_push(user, d)
        elif kind == "doc_decision" and d and d.get("state") == "pending":
            if not msg.get("approve"):
                d["state"] = "discarded"
                chatdrafts.save(d)
                docstyle.note_feedback(d["kind"], "disapproved")
                await doc_send(user, {"type": "doc_discarded", "id": did})
                return
            info = doc_info(user)
            if not (info["connected"] and info["confirmed"]) or did in doc_busy:
                await doc_push(user, d)
                return
            doc_busy.add(did)
            try:
                f = await asyncio.to_thread(chatdoc.upload, doc_drive, info["account"], d)
                edit = bool(msg.get("edit"))
                d.update(state="saved", drive={"id": f.get("id"), "link": f.get("webViewLink"), "account": info["account"]})
                docstyle.note_feedback(d["kind"], "edited" if edit else "approved", excerpt=d["content"][:900])
                chatdrafts.save(d)
                log.info("chat document saved to Google Drive kind=%s", d["kind"])
                await doc_send(user, {"type": "doc_saved", "id": did, "name": chatdoc.drive_name(d), "folder": chatdoc.FOLDER,
                                      "account": info["account"], "link": f.get("webViewLink") or "", "kind": d["kind"], "edit": edit})
            except Exception as e:  # noqa: BLE001
                log.warning("chat document upload failed: %s", type(e).__name__)
                await doc_send(user, {"type": "doc_error", "text": "Google didn't accept it. Nothing was lost: the document is still here. Check the internet and tap Approve again."})
                await doc_push(user, d)
            finally:
                doc_busy.discard(did)
        elif kind == "doc_redo" and d:
            d["state"] = "discarded"
            chatdrafts.save(d)
            docstyle.note_feedback(d["kind"], "changed", str(msg.get("changes", "")), remember=msg.get("remember") is not False)
            asyncio.create_task(doc_make(user, d["kind"], d["request"], d.get("notes", ""), str(msg.get("changes", ""))[:500]))
    def learning_ask(question: str) -> tuple[str, list]:
        """Stage 5c: what memory would give for this question now (same retrieval as a reply, k=3; no LLM)."""
        qv = embedder.query(question) if embedder else None
        res = recall.retrieve(question, qv, None, k=3)
        g = grounding.label(res, controller.classify(question, known_names()).kind)
        return g.label, [(h.memory.id, h.memory.created, grounding.hit_label(h).label) for h in res.hits]

    flowers = Flowers(store)   # 2026-11-05: flowers as gifts of appreciation (core/flowers.py)
    from evolve import share as evolve_share
    curiosity = Curiosity(store, cfg.ask_enabled, cfg.ask_every_minutes, cfg.ask_min_turns, answered=answered_on_phone,
                          extra=learning.approved_questions, photos=lambda: initiative.photo_questions(store),
                          dreams=lambda: evolve_share.questions() + dreamq.questions())   # unknowns from my dreams that I agreed to ask about, + finished Echo Evolve research offered as an idea (evolve/share.py; same limits)

    def check_conflicts_later(m: Memory, dup: bool) -> None:
        """New memory → look for contradictions in the background (the language model may be busy replying)."""
        if dup or m.kind == "summary":
            return
        def run():   # CA 2.0: waits until nobody is talking (it used to run right while Echo replied)
            give_up = time.time() + 3600
            while time.time() < give_up:
                try:
                    if (n := SCHED.in_thread("conflicts", conflict_check.check, store, m, conflict_judge)):
                        log.info("memory %s: %d possible conflict(s) flagged for review", m.id, n)
                    return
                except Preempted:
                    time.sleep(5)
                except Exception as e:
                    log.warning("conflict check failed: %s", type(e).__name__)
                    return
        threading.Thread(target=run, daemon=True, name="memory-conflicts").start()
    lessons_path = Path(store.path).parent / "lessons.json"   # core/trainer.py: rules learned in "Train Echo"
    # 2026-11-26 (speed, switch "prompt_compact" in config/evolution.json): three trained lessons only repeat rules the instructions already state in full
    # (the emoji paragraph, "Who is who", "Time passes" / cameras in core/worldnote.py). Left out of the prompt only; lessons.json is untouched.
    COVERED_LESSONS = ("Emojis are my punctuation", "When the owner tells me what he is about to do", "Time passes between messages")

    def compose_prompt() -> str:
        block = training.lessons_block(lessons_path)
        if evolution_switch("prompt_compact"):
            block = "\n".join(ln for ln in block.split("\n") if not any(c in ln for c in COVERED_LESSONS))
        return load_personality(cfg) + SYSTEM_EXTRA + block

    prompt = {"text": compose_prompt()}   # reloaded when a personality version is restored or a lesson changes
    voice_cfg = ROOT / "config" / "voice.json"   # {"stt": "parakeet" | "whisper", "reference": ...}
    stt_choice = (json.loads(voice_cfg.read_text()).get("stt") if voice_cfg.exists() else None) or "whisper"
    stt = stt or make_stt(stt_choice, cfg.voice.stt_model, cfg.voice.language)
    stt_ready = {"ok": False}
    notes_diet = evolution_switch("notes_diet")   # Evolution 1a'; off unless config/evolution.json or ECHO_NOTES_DIET says on
    tools_on = os.environ.get("ECHO_TOOLS", "1") != "0"   # Echo's own web tools (core/tools.py); 0 turns them off
    look_ack = tools_on and evolution_switch("look_ack")   # Evolution: say "let me look that up" at once when a page or search is fetched
    tools_cfg = ROOT / "config" / "tools.json"                # follow_links any|same_site|never, max_pages (core/permissions.py)
    tool_audit = permissions.Audit(Path(store.path).parent / "tool_audit.sqlite")   # beside the memory DB (tests: a temp dir)
    code_model = getattr(cfg.llm, "code_model", None) if hasattr(backend, "stable_tools") else None   # coding requests go to this model (core/codetask.py)
    mesh_think = evolution_switch("mesh_think")                 # a self-contained maths/logic question may think on the owner's own mesh computers first (core/meshoffload.py)
    role_hint = evolution_switch("role_hint")                   # one line telling the model that what the person says about themselves is about them (off until measured)
    detail_check = evolution_switch("detail_check")             # 2026-11-25: a question for a detail (brand, price, year, name ...) that none of the found notes holds gets a one-time "say I don't know" check (core/metacog.py detail_note); off until measured
    think_hard = evolution_switch("think_hard")                 # hard questions think first (core/controller.py "reasoning"); off until measured
    think_budget = evolution_value("think_budget_s", 45.0)       # seconds a hard question may think before it is answered the ordinary way
    quiet_batch = evolution_switch("quiet_batch")   # Speed 2026-11-19: background fact reading in quiet batches (see quiet_jobs)
    if tools_on and hasattr(backend, "stable_tools") and evolution_switch("stable_tools"):
        # Speed 2026-11-19: every reply carries the same tool list, so tool turns and plain turns share one prompt beginning
        # (see core/llm.py). Off when the owner turns Echo's tools off in config/tools.json. Rollback: "stable_tools": false.
        backend.stable_tools = lambda: tools.offered_schemas("") if permissions.load_settings(tools_cfg)["enabled"] else None
    tools.AUDIT = tool_audit
    # core/workspace.py (Stage 1a, observe only): one record per turn, no text, kept 30 days
    wslog = cws.WorkspaceLog(Path(store.path).parent / "workspace.sqlite")
    recall_info: dict = {}
    # UCA2 Phase 2's NDAS shadow (core/attention.py) was retired in CA 2.0 Phase 7 (see core/executive.py)
    # CA 2.0 Phase 10: long-term evaluation, dormant until each measure has enough data (config/longterm.json)
    lterm = longterm.LongTerm(Path(store.path).parent / "longterm.sqlite", ROOT / "config" / "longterm.json")

    def run_longterm() -> dict:
        s = lterm.settings()
        r = lterm.run(wslog.records(s["window_days"]), development.report(trainer.lessons(), conversation_turns()),
                      curiosity.state(), store)
        log.info("long-term evaluation: %s", {k: v["state"] for k, v in r.items()})   # states only
        return r
    keeper = executive.CacheKeeper()   # CA 2.0 Phase 7: records the model-cache state per turn and the re-reads
    # the owner 2026-11-25: replies must start in 2-3 s. After every reply, read the conversation exactly up to where the NEXT message begins (the same exact warm-up as at startup),
    # so that message re-reads only what is new (measured in Phase 7: 6 s -> 0.25-2.5 s). It has no off switch: core/speedlock.py holds it on.
    # 2026-11-25 (later): not switchable any more: core/speedlock.py holds it on whatever a file or variable says.
    turn_warm_on = True
    speed_state: dict = {"last": speedlock.check(), "at": time.time()}        # the speed lock's first look, at startup (it also puts the config switches back if anything flipped them)
    turn_warm_task: dict = {"t": None}

    # 2026-11-02: what I last offered to open/play ("would you like to…"), for a "yes". One Echo, one conversation, so it's
    # kept here, not per connection (the window reconnects; a relayed message is its own connection).
    pending_offer: dict = {}
    last_opened: dict = {}   # 2026-11-02: what I opened last in Chrome ({"host", "name", "at"}), for "close that"
    last_play: dict = {}     # 2026-11-03: the song I played last ({"artist", "vid", "at"}), for "a different song by them"
    last_photo: dict = {}    # 2026-11-03: the photo we were last talking about ({"sha", "at"}), for "show me the picture"
    # CA 2.0 Phase 2: what I was in the middle of survives a restart (core/state.py), each item only while fresh
    cstate = CognitiveState(Path(store.path).parent / "state.json")
    crisis = crisis_mod.Crisis()   # the always-on safety net: danger talk gets 988/911 at once, before anything else (core/crisis.py)
    crisis_alert_at = {"at": 0.0}  # when the owner was last texted about a crisis (never more than one text in 30 minutes)
    topic_offer: dict = {}         # a plugin Echo just offered to open ("Want me to open the Meal Planner?"): a yes opens it (config/plugin_topics.json)
    pinned = pinned_mod.Pinned()   # shared stories/analogies/projects stay one open thread (core/pinned.py; config/pinned.json)
    edim = edim_link.EdimLink(cstate)   # EDIM + awareness: off | shadow | on (core/edim_link.py)
    if edim.precision_on:   # Orion Stage 2: per-hit precision weights retrieval only in mode "on" (shadow records, changes nothing)
        recall.precision = edim.fe.ledger
    lean_on = evolution_switch("lean") and lean4.available()   # Evolution: Lean 4 checks arithmetic and logic (core/leanassist.py); off unless config says on
    person_window_on = evolution_switch("person_window")   # 11-17 review: each person sees only their own turns in the conversation window (core/privacy.py person_visible)
    emoji_guard_on = evolution_switch("emoji_guard")   # the owner 11-17: emoji as punctuation (core/schema.py emoji_policy); off unless config/evolution.json says on
    premise_on = evolution_switch("premise")   # training 2026-11-24: a wrong simple arithmetic premise gets one note (core/premise.py)
    presence_on = evolution_switch("presence")   # Phase 5: camera arrivals as awareness + a one-time note (never an unprompted announcement)
    presence_state = presence_mod.Presence()
    interrupt_on = evolution_switch("interrupt")   # Phase 5: the saved reply is what they heard when they talked over Echo (core/interrupt.py)
    interrupt_notes: dict = {}
    cards_mode = (os.environ.get("ECHO_CARDS") or str(evolution_value("cards", "shadow"))).lower()   # Phase 2: off | shadow (records, shows nothing) | on
    card_flows: dict = {}
    card_last: dict = {}
    honest_on = evolution_switch("honesty")   # Phase 1: say so when a reply promises an action nothing performed (core/honesty.py)
    variety_on = evolution_switch("variety")   # Phase 1: name his repeated openers/closers so the next reply differs (core/variety.py)
    conv_bound_on = evolution_switch("conv_bound")   # Phase 1: questions about this conversation are not web searches (core/convrefs.py)
    store.win_most = int(evolution_value("window_most", 24)); store.win_keep = int(evolution_value("window_keep", 8))   # Phase 1: longer conversation window
    goals_on = evolution_switch("goals")   # Evolution item 4: goals that last (core/goals.py); off unless config/evolution.json says on
    goals_book = Goals(Path(store.path).parent / "goals.sqlite") if goals_on else None
    if (r := cstate.restored_offer(browser.Action)):
        pending_offer.update(act=r[0], at=r[1])
    if (o := cstate.get("opened")):
        last_opened.update(o)
    if cstate.restored_from:
        log.info("cognitive state restored from %s (offer %s, opened %s)", cstate.restored_from,
                 "yes" if pending_offer else "no", "yes" if last_opened else "no")

    def entity_names(ids) -> list[str]:
        ids = [i for i in ids or [] if isinstance(i, int)][:12]
        if not ids:
            return []
        try:
            q = f"SELECT id, name FROM entities WHERE id IN ({','.join('?' * len(ids))})"
            names = dict(store.db.execute(q, ids).fetchall())
            return [names[i] for i in ids if i in names]
        except Exception:  # noqa: BLE001
            return []
    known = {"names": frozenset(), "at": 0.0}   # entity names for core/controller.py, refreshed every 5 min

    def known_names() -> frozenset:
        if time.time() - known["at"] > 300:
            try:
                known["names"] = frozenset(e["name"].lower() for e in ents.list()   # people/pets/places only:
                                               if e.get("name") and e.get("type") in ("person", "pet", "place"))
            except Exception:  # noqa: BLE001
                pass
            known["at"] = time.time()
        return known["names"]
    from core.claude_helper import ClaudeHelper   # optional: the owner's Claude account for background jobs (off by default)
    helper = ClaudeHelper(ROOT / "config" / "claude.json", ROOT / "data" / "claude-usage.json")
    from core.hubhelper import HubHelper   # optional: EchoLink Hub (tower + other LAN machines) for coding and heavy text jobs
    hub = HubHelper(ROOT / "config" / "hub.json")

    def reload_lessons() -> None:
        prompt["text"] = compose_prompt()
        log.info("lessons changed: instructions reloaded")
    trainer = training.Trainer(Path(store.path).parent / "training.sqlite", lessons_path, ROOT / "docs" / "TRAINING_REQUESTS.md",
                               helper, instructions=lambda: prompt["text"], on_lessons=reload_lessons)

    from core import daydream   # Daydream (2026-11-04): the owner's development Mac only; hidden everywhere else
    dd_cfg = daydream.load_config(daydream.CONFIG)
    dd_on = daydream.available(dd_cfg)
    dd_local = daydream.Local(cfg.llm.host, cfg.llm.model, {"temperature": cfg.llm.temperature, **cfg.llm.options},
                              lambda: prompt["text"], think=dd_cfg["local_think"], timeout_s=dd_cfg["task_timeout_s"])
    log.info("daydream %s", "available" if dd_on else "off")
    from core import daydream_score, daydream_train
    dd_examples = daydream_train.Examples() if dd_on else None
    dd_activity = {"at": 0.0}   # last message from anyone: score-card comparisons wait for quiet

    async def dd_quiet(seconds: float = 60) -> None:
        while time.time() - dd_activity["at"] < seconds:
            await asyncio.sleep(5)

    async def dd_compare(res) -> None:
        """After the owner has his answer: score Echo alone and Echo + tower on the same task (score card, step 3)."""
        try:
            card = await daydream_score.compare_live(res, dd_local, daydream.merge_prompt, dd_quiet)
            log.info("daydream score card %s: %s", res.id, card.get("summary"))
            if dd_examples is not None:   # step 5: a training example, kept or left out with the reason
                ex = await asyncio.to_thread(dd_examples.consider, res, card, dd_cfg["training"]["min_score"])
                log.info("daydream example %s: include=%s (%s)", res.id, ex["include"], ex["reason"])
        except Exception as e:  # noqa: BLE001  (a score card must never disturb Echo)
            log.warning("daydream score card failed: %s", type(e).__name__)

    async def warm_stt():  # load speech recognition in the background so the first voice turn is fast
        try:
            if getattr(stt, "name", "") == "parakeet":   # the service loads itself; wait for it (Whisper only if needed)
                for _ in range(120):
                    if await asyncio.to_thread(stt.healthy):
                        break
                    await asyncio.sleep(2)
            await stt.transcribe(np.random.default_rng(0).normal(0, 0.05, 16000).astype(np.float32))
            stt_ready["ok"] = True
        except Exception as e:
            log.warning("stt warmup failed: %s", type(e).__name__)

    def last_turn_row():
        r = store.db.execute("SELECT id, ts FROM turns ORDER BY id DESC LIMIT 1").fetchone()
        return (r["id"], r["ts"]) if r else (None, None)

    _bg_up: dict = {"at": 0.0, "ok": False}

    def bg_target() -> tuple[str, str]:
        """(host, model) for the background text jobs (conversation notes, facts). 2026-11-26: they ran on Echo's own model and every one pushed the
        conversation out of its cache (a 37 s re-read each; a first reply that landed after one took 40 s). With config/evolution.json "bg_host" set
        they go to the tower instead, and fall back to Echo's own model if the tower does not answer."""
        try:
            ev = json.loads((ROOT / "config" / "evolution.json").read_text())
            h, m = ev.get("bg_host"), ev.get("bg_model")
            if h and m:
                if time.time() - _bg_up["at"] > 60:
                    try:
                        _bg_up.update(at=time.time(), ok=httpx.get(h.rstrip("/") + "/api/tags", timeout=1.5).status_code == 200)
                    except Exception:  # noqa: BLE001
                        _bg_up.update(at=time.time(), ok=False)
                if _bg_up["ok"]:
                    return h, m
        except Exception:  # noqa: BLE001
            pass
        return cfg.llm.host, cfg.llm.model

    async def reread(why: str) -> None:
        """CA 2.0 Phase 7 (core/executive.py): read the instructions + conversation into the model's cache now, so the
        next reply only reads what's new. A scheduler job like all background LLM work: someone talking stops it."""
        if not hasattr(backend, "warm"):
            return
        tid, _ = last_turn_row()
        t = time.perf_counter()
        # 2026-11-26: warm the conversation AS THE LAST SPEAKER SEES IT. With person_window on, each person's window hides the other's turns; warming with
        # no speaker cached a different history than the owner's real message, so the first reply after a quiet spell diverged right after the instructions
        # (token 6,565 of 8,318) and re-read everything (41 s on the tablet, 08:48). Measured in the model server's log.
        try:
            r = store.db.execute("SELECT speaker FROM turns WHERE role='user' AND speaker IN ('owner','loved_one') ORDER BY id DESC LIMIT 1").fetchone()
            who = r[0] if r else None
        except Exception:  # noqa: BLE001
            who = None
        await SCHED.run("warm", backend.warm(build_messages("Hello.", speaker=who, warm_only=True, refresh=True)))
        ms = (time.perf_counter() - t) * 1000
        was = SCHED.cache_restored()
        keeper.done(why, ms, tid)
        log.info("conversation re-read (%s%s): %d ms", why, f"; model last used by {was['by']}" if was else "", round(ms))

    async def warm_llm():  # read Echo's instructions + recent conversation now, so the first reply is quick
        await asyncio.sleep(2)
        # (2026-11-02: a reply waited ~9 s behind this warm-up right after a restart: it stops for a reply; 2026-11-25: and now tries again once it is quiet)
        await keep_warm(reread, lambda: last_turn["at"], "startup", Preempted)

    last_turn = {"at": time.time()}
    photo_cons: dict = {}   # index file time at the last photo consolidation
    originals = {"at": 0.0}   # last time finished days were archived and new originals catalogued

    def consolidate_due(now: float) -> bool:
        """Nightly (2–5 am) once quiet for 10 minutes; or any time if it hasn't run for 30 hours."""
        last = json.loads(store.get_meta("consolidation_last", "{}")).get("at", 0)
        if now - last_turn["at"] < 600:
            return False
        return now - last > 30 * 3600 or (now - last > 20 * 3600 and 2 <= time.localtime(now).tm_hour < 5)

    def run_consolidation() -> dict:
        r = consolidate.run(store, ents, embedder.model if embedder else None, conflict_judge, vindex=recall.index)
        if not r["ok"]:
            log.warning("memory upkeep stopped: %s", "; ".join(r["problems"]))
            return r
        log.info("memory upkeep: %d links, %d repeats, %d conflicts flagged, %d patterns, %.1f s", r["links"],
                 r["repeats"], r["conflicts_flagged"], len(r["patterns"]), r["seconds"])
        try:   # Phase 6 dream-to-wake: insights the Dream Bridge received since last time become candidates and run the automatic checks. Nothing is approved here:
            ins = insights_mod.sync_from_bridge(store.db, is_private=privacy.is_private)   # only the owner's PIN on the Echo Evolve screen approves one
            if ins["new"]:
                log.info("dream insights: %d new, %d ready for the owner's decision, %d turned down by the checks", ins["new"], ins["evaluated"], ins["rejected"])
        except Exception as e:  # noqa: BLE001
            log.warning("dream insights sync failed: %s", type(e).__name__)
        if Path(store.path).resolve() != cfg.resolve(cfg.memory_db).resolve():
            return r   # snapshots only ever of Echo's own memory database
        folder = cfg.resolve(cfg.backup_dir)   # nightly snapshot (14 daily, 12 monthly, yearly); weekly restore drill
        try:
            snap = mem_backup.snapshot(store, folder)
            log.info("memory snapshot: %s", ", ".join(snap["made"]) or "already made today")
            last = json.loads((folder / "drill.json").read_text())["at"] if (folder / "drill.json").exists() else 0
            if time.time() - last > 7 * 86400:
                d = mem_backup.drill(store, folder, cfg.resolve(cfg.dataset_root))
                log.info("restore drill: %s in %.1f s", "ok" if d["ok"] else "FAILED", d["total_s"])
        except Exception as e:
            log.warning("memory snapshot/drill failed: %s: %s", type(e).__name__, e)
        return r

    def keep_originals():
        """Level 1 upkeep (memory/archive.py): link old notes once, archive finished days, catalogue new originals."""
        root = cfg.resolve(cfg.dataset_root)
        if (n := archive.link_old_notes(store)):
            log.info("old conversation notes linked to their turns: %d", n)
        if (days := archive.archive_days(store, root)):
            log.info("conversation days archived: %d", len(days))
        c = archive.catalogue(store, root, max_bytes=2 << 30)   # at most 2 GB read per run; the rest next time
        if c.get("added") or c.get("changed"):
            log.info("originals catalogued: %s", c)

    def speech_seconds(text: str) -> float:
        """Roughly how long the owner's voice takes to say this (measured 2026-11-02: ~17 characters per second)."""
        return len(text or "") / 17 if cfg.voice and getattr(cfg.voice, "tts_url", None) else 0.0

    async def summarize_when_quiet():
        """Every 15 s: if nobody has spoken for 20 s, write notes for conversation that slid out of view, then re-read
        the (changed) instructions so the next reply is still quick."""
        while True:
            await asyncio.sleep(15)
            if embedder:   # vectors for new/edited memories (one quick query when there's nothing to do)
                try:
                    if (n := await asyncio.to_thread(embedder.index, store)):
                        log.info("memory vectors made: %d", n)
                except Exception as e:
                    log.warning("memory vectors failed: %s", type(e).__name__)
            if hasattr(stt, "release_idle_fallback"):   # Whisper fallback (2.3 GB) only while it's being used
                try:
                    await asyncio.to_thread(stt.release_idle_fallback)
                except Exception as e:  # noqa: BLE001
                    log.warning("whisper unload failed: %s", type(e).__name__)
            try:   # the music-splitting model (part 2 of listening with the owner) only while it's being used
                if await asyncio.to_thread(hear.release_idle):
                    log.info("hearing: music-splitting model let go after 10 idle minutes")
            except Exception as e:  # noqa: BLE001
                log.warning("hearing release failed: %s", type(e).__name__)
            if time.time() - speed_state["at"] > 600:      # the speed lock looks again every 10 minutes (puts the config switches back; reports anything else)
                speed_state["at"] = time.time()
                try:
                    speed_state["last"] = await asyncio.to_thread(speedlock.check)
                except Exception as e:  # noqa: BLE001
                    log.warning("speed check failed: %s", type(e).__name__)
            if time.time() - last_turn["at"] < 20 or not SCHED.quiet() or not hasattr(backend, "warm"):
                continue
            try:
                await quiet_jobs()
                # CA 2.0 Phase 7: after a 30-minute break the window restarts → read the conversation now, once, so the
                # next message doesn't wait for it (measured: memory questions 6–7 s → 3.2–3.8 s; core/executive.py)
                tid, ts = last_turn_row()
                if os.environ.get("ECHO_CACHE_KEEPER", "1") != "0" and (why := keeper.due(tid, ts)) and not await facts_backlog():
                    await reread(why)
            except Preempted:   # someone started talking (or work is paused): the rest waits for the next quiet pass
                continue

    held = {"since": None}

    async def facts_backlog() -> bool:
        """quiet_batch: are memories still waiting to be read for facts? Then the conversation re-read waits until they are
        done (one re-read at the end, not after every batch). Never holds it back for more than 30 minutes (a stuck item)."""
        if not quiet_batch:
            return False
        if not await asyncio.to_thread(ents.pending, 1):
            held["since"] = None
            return False
        held["since"] = held["since"] or time.time()
        return time.time() - held["since"] < 1800

    async def quiet_jobs():
        """Background work while nobody is talking (CA 2.0 Phase 2, core/sched.py): every language-model step runs as a
        scheduler job, so it is cancelled the moment someone speaks and simply retried on a later pass."""
        if True:
            try:   # Stage 5c: did learning help? re-ask decided objectives against memory (no LLM; every 10 min each)
                for chk in await asyncio.to_thread(mem_gaps.check_learning, learning, learning_ask):
                    if chk["outcome"] != "not_yet":
                        log.info("learning check: objective %d %s", chk["id"], chk["outcome"])
            except Exception as e:  # noqa: BLE001
                log.warning("learning check failed: %s", type(e).__name__)
            answers = curiosity.pop_answers()   # the owner's answers to my questions → suggestions on My memories
            for i, a in enumerate(answers):
                try:
                    await asyncio.to_thread(SCHED.in_thread, "suggestions", suggest_memories,
                                            {"transcript": a["text"], "question": a["question"],
                                             "source": a["source"], "period": a["period"]})
                except Preempted:
                    curiosity.requeue(answers[i:])   # not lost: done on the next quiet pass
                    raise
            try:
                if (n := archive.build_episodes(store)):
                    log.info("episodes made: %d", n)
                if time.time() - originals["at"] > 3600:
                    originals["at"] = time.time()
                    await asyncio.to_thread(keep_originals)
            except Exception as e:
                log.warning("originals upkeep failed: %s: %s", type(e).__name__, e)
            try:
                n = await asyncio.to_thread(SCHED.in_thread, "summaries", summarizer.summarize_pending, store,
                                            len(store.turns_window()), *bg_target(), 4, helper)
                if n:
                    log.info("conversation notes saved: %d", n)   # the notes themselves are not logged
                    await reread("changed")
            except Exception as e:
                log.warning("conversation notes failed: %s", type(e).__name__)
            if time.time() - last_turn["at"] < 20:
                return
            try:
                if consolidate_due(time.time()):
                    await asyncio.to_thread(SCHED.in_thread, "consolidation", run_consolidation)
            except Exception as e:
                log.warning("memory upkeep failed: %s: %s", type(e).__name__, e)
            try:   # memories changed (new facts, "remember that", upkeep): refresh the pack now, while it's quiet, and
                # read the new prompt once, so the next reply doesn't have to (~20 s on qwen3.5 after a change)
                # Speed 2026-11-19 (quiet_batch): while memories are still waiting to be read for facts, don't refresh and
                # re-read after every one (a ~30 s re-read each time, then the next fact evicted it again): once, at the end
                # of the backlog (safety: never held back more than 30 minutes). Replies keep the old pack meanwhile, as always.
                backlog = await facts_backlog()
                if pack.stale() and time.time() - last_turn["at"] >= 20 and not backlog:
                    pack.get(refresh=True)
                    await reread("changed")
                    log.info("context pack refreshed and read")
            except Exception as e:
                log.warning("context pack refresh failed: %s", type(e).__name__)
            try:   # documents and web pages someone asked me to learn (one at a time)
                if (n := await asyncio.to_thread(learner.process_pending, 1)):
                    log.info("learning jobs finished: %d", n)
            except Exception as e:
                log.warning("learning failed: %s", type(e).__name__)
            try:   # people, places and facts from memories (~8 s each on the local model), ONE per pass and only if
                # it's still quiet: two in a row kept the GPU busy ~16 s, long enough to collide with the next reply's voice
                # Speed 2026-11-19 (quiet_batch): not during a chat (every fact read gives the model another prompt and the
                # conversation has to be re-read, ~30 s): after 2 quiet minutes, up to 5 in a row (still stops the moment
                # someone speaks; what's done is kept). Off: one per pass after 20 s, as before.
                if time.time() - last_turn["at"] >= (120 if quiet_batch else 20) and \
                        (n := await asyncio.to_thread(SCHED.in_thread, "facts", ents.extract_pending, *bg_target(),
                                                      5 if quiet_batch else 1)):
                    log.info("memories read for people and facts: %d", n)
            except Exception as e:
                log.warning("fact extraction failed: %s", type(e).__name__)
            try:   # CA 2.0 Phase 10: long-term evaluation, at most once a day (no model call; dormant measures only count)
                if lterm.due():
                    await asyncio.to_thread(SCHED.in_thread, "longterm", run_longterm)
            except Preempted:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("long-term evaluation failed: %s", type(e).__name__)
            try:   # CA 2.0 Phase 4: photo memories get camera dates, same-day links and the collection overview
                ip = photos.index_path
                if ip.exists() and ip.stat().st_mtime != photo_cons.get("mtime"):
                    r = await asyncio.to_thread(SCHED.in_thread, "photo-memory", photos.consolidate)
                    photo_cons["mtime"] = ip.stat().st_mtime
                    if r.get("updated") or r.get("overview") in ("made", "updated"):
                        log.info("photo memories consolidated: %s", r)
            except Exception as e:  # noqa: BLE001
                log.warning("photo consolidation failed: %s", type(e).__name__)

    async def _app_watcher():
        await getattr(app.state, 'plugin_watcher', lambda: asyncio.sleep(0))()

    @asynccontextmanager
    async def lifespan(_app):
        SCHED.attach(asyncio.get_running_loop())   # background LLM calls run here, so they can be cancelled
        tasks = [asyncio.create_task(warm_stt()), asyncio.create_task(warm_llm()), asyncio.create_task(summarize_when_quiet()), asyncio.create_task(_app_watcher())]
        yield
        for t in tasks:
            t.cancel()

    studio = studio or Studio(cfg.resolve(cfg.dataset_root))
    faces = faces or FaceLibrary(cfg.resolve(cfg.dataset_root))
    accum = accumulator_mod.Accumulator(cfg.resolve(cfg.dataset_root), studio_factory=lambda root: Studio(root))   # Echo Accumulator: onboarding a person Echo will echo (core/accumulator.py)
    _subject_studios: dict = {}

    def subject_of(subject: str = "") -> str | None:
        """None = the original user (the Avatar Collector as it always was); otherwise another person's slug, who has a vault of their own."""
        if not subject or subject == accumulator_mod.ORIGINAL:
            return None
        try:
            s = accum.get(subject)
        except accumulator_mod.AccError as e:
            raise HTTPException(404, str(e))
        return None if s.get("original") else s["slug"]

    def studio_for(subject: str = "") -> Studio:
        slug = subject_of(subject)
        return studio if slug is None else _subject_studios.setdefault(slug, Studio(accum.vault_root(slug)))

    def root_for(subject: str = "") -> Path:
        slug = subject_of(subject)
        return cfg.resolve(cfg.dataset_root) if slug is None else accum.vault_root(slug)
    plugins.set_accumulator_provider(lambda: accum.snapshot())
    app = FastAPI(title="Echo Core", lifespan=lifespan)
    # DNS-rebinding guard (Stage 8, the owner OK'd 2026-11-01): a web page whose own domain is made to point at 127.0.0.1
    # would otherwise talk to me as if it were this Mac. Only these names are answered (HTTP and WebSocket); everything
    # here is reached as 127.0.0.1:8765 (scripts, Chrome window). Tailscale serves only the phone gateway (:8770).
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.get("/api/workspace/current")
    def workspace_current():
        """CA 2.0 Phase 3: the shared workspace right now — focus (state), carry-over from before a break, open items."""
        carry, ids = focus.carryover(store)
        cur = curiosity.pending()
        return {"state": cstate.snapshot(), "carryover": {"turn_ids": ids, "lines": carry.count("\n- ") + (1 if carry else 0)},
                "open": {"my_question": bool(cur), "offer": bool(pending_offer),
                         "learning_objectives": len(learning.objectives("open"))},
                "scheduler": SCHED.snapshot()["background"]}

    @app.get("/api/state")
    def cognitive_state():
        """CA 2.0: what Echo is in the middle of (survives restarts). Ids and labels only."""
        return cstate.snapshot()

    @app.get("/api/pinned")
    def pinned_report():
        return pinned.report()

    @app.get("/api/dialogue")
    def dialogue_state():
        """EDIM + awareness (Phase 3): modes, topics/threads, focus, update times, errors. Localhost only."""
        return edim.report()

    @app.get("/api/lean")
    def lean_state():
        """Lean 4 status (core/lean.py): is it installed, which binary. Localhost only."""
        return {"switch": evolution_switch("lean"), "available": lean4.available(), "binary": lean4.find_lean()}

    @app.get("/api/feeling")
    def feeling_state():
        """Orion Stage 1: prediction error records (numbers and labels only). Localhost only."""
        return edim.feeling_report()

    @app.get("/api/executive")
    def executive_state(days: int = 7):
        """CA 2.0 Phase 7: what the executive decided and why (counts per module and reason), the model-cache re-reads,
        and the wait for the first word by cache state at the start of the turn. Ids and rule names only."""
        return {**executive.report(wslog.records(days)), "cache_keeper": keeper.snapshot(),
                "cache_disturbed_by": (SCHED.cache_disturbed or {}).get("by"),
                "retired": {"ndas": "CA 2.0 Phase 7 (D3): never changed a reply; 0 memories added over retrieval"}}

    @app.get("/api/presence")
    def presence_info():
        """Phase 5: who the camera thinks is here (a person, not identified), recent transitions, and whether a note is waiting."""
        return {"on": presence_on, "here": presence_state.here, "pending": presence_state.pending, "recent": presence_state.log[-10:]}

    @app.get("/api/workers")
    def workers_state():
        """Phase 4: the Mesh workers as Echo sees them (core/workers.py): online/health/models/load, the routes, and the last jobs. Never blocks: 2 s limit, no worker is on the reply path."""
        st = workers_mod.status()
        return {**st, "routes": workers_mod._cfg(ROOT).get("routes", {}), "recent_jobs": workers_mod.history(n=8) if st["reachable"] else []}

    @app.get("/api/cards")
    def cards_state():
        """Phase 2: topic cards: mode, what each conversation currently shows, the last decision and the recent decision log (ids only)."""
        return {"mode": cards_mode, "shown": {k: f.shown for k, f in card_flows.items()}, "last": card_last,
                "recent": {k: f.log[-10:] for k, f in card_flows.items()}, "registry": [c["id"] for c in cardflow.load_cards()]}

    @app.get("/api/scheduler")
    def scheduler_state():
        """CA 2.0: what background work is doing and why it waits (conversation first)."""
        return SCHED.snapshot()

    @app.post("/api/scheduler")
    def scheduler_set(body: dict):
        """{"pause": true|false|null}: pause all background work now (null = follow config/scheduler.json)."""
        p = body.get("pause")
        if p not in (True, False, None):
            raise HTTPException(400, "pause must be true, false or null")
        SCHED.manual_pause = p
        log.info("background work %s by the owner", {True: "paused", False: "resumed", None: "back to settings"}[p])
        return SCHED.snapshot()

    @app.get("/api/answers")
    def answers_list():
        """The answer book: what Echo looked up and kept (the loved one's entries are masked)."""
        return {"count": answer_book.count(), "answers": answer_book.items()}

    @app.get("/api/docstyle")
    def docstyle_summary():
        """What Echo has learned about the loved one's document preferences (for the owner to see)."""
        return docstyle.summary()

    @app.delete("/api/docstyle")
    def docstyle_forget():
        docstyle.forget()
        return {"ok": True}

    @app.delete("/api/answers/{aid}")
    def answers_forget(aid: int):
        if not answer_book.forget(aid):
            raise HTTPException(404, "no such answer")
        return {"ok": True}

    @app.get("/api/learning/objectives")
    def learning_objectives(status: str = "open"):
        """Stage 5a: gaps Echo noticed, as proposed learning objectives (nothing happens until the owner decides)."""
        return {"objectives": learning.objectives(status), "stats": mem_gaps.learning_stats(learning)}

    @app.post("/api/learning/objectives/{gid}")
    async def learning_decide(gid: int, body: dict):
        decision, note = str(body.get("decision", "")), str(body.get("note", ""))
        if decision not in mem_gaps.DECISIONS:
            raise HTTPException(400, f"decision must be one of {mem_gaps.DECISIONS}")
        job = None
        if decision == "research":   # only from a source the owner gives, through the safe reader (memory/learn.py)
            url = str(body.get("url", "")).strip()
            if not url:
                raise HTTPException(400, "give a web address to learn this from")
            try:
                job = await asyncio.to_thread(learner.add_web, url, "")
            except (ValueError, RuntimeError, httpx.HTTPError) as e:
                raise HTTPException(400, str(e) or type(e).__name__)
            note = f"learn job {job}: {url}"
        if not learning.decide(gid, decision, "owner:panel", note):
            raise HTTPException(404, "no such objective")
        return {"ok": True, "job": job, "history": learning.history(gid)}

    self_cache: dict = {"model": None, "at": 0.0}

    async def current_self(max_age: float = 300) -> dict:
        """The self-model, rebuilt at most every 5 minutes (Stage 7b uses it for questions about Echo himself)."""
        if self_cache["model"] is None or time.time() - self_cache["at"] > max_age:
            self_cache.update(model=await gather_self(), at=time.time())
        return self_cache["model"]

    @app.get("/api/self")
    async def self_model():
        """Stage 7a: Echo's self-model, built from the live system."""
        return await current_self(max_age=0)

    async def gather_self() -> dict:
        f: dict = {"name": "Echo", "owner": "the owner", "loved_one": "the loved one"}
        try:
            f["personality_version"] = versions.current_id()
            prof = persona.load_profile(pdir) or {}
            f["traits"] = len(prof.get("traits") or [])
        except Exception:  # noqa: BLE001
            pass
        try:
            f["voice"] = (await tts_client.get("/health", timeout=1.5)).status_code == 200
        except Exception:  # noqa: BLE001
            f["voice"] = False
        f["stt"] = stt_ready["ok"]
        f["speakers"], f["speaker_names"] = bool(speakers.profiles), sorted(x.title() for x in speakers.profiles)
        f["tools"] = bool(tools_on and permissions.load_settings(tools_cfg)["enabled"])
        try:
            f["browser_places"] = len(json.loads((ROOT / "config" / "browser.json").read_text()).get("shortcuts", []))
            f["browser"] = True
        except Exception:  # noqa: BLE001
            f["browser"] = False
        try:
            mj = json.loads(music_list.read_text())
            f["music"], f["music_genres"] = True, len(mj.get("approved_genres", []))
        except Exception:  # noqa: BLE001
            f["music"] = False
        f["curiosity"], f["learning"], f["remember"] = bool(curiosity.enabled), True, True
        f["helper"] = bool(helper.status().get("enabled"))
        db = store.db
        q = lambda sql: db.execute(sql).fetchone()[0]   # noqa: E731
        f["memory"] = {"confirmed": q("SELECT count(*) FROM memories WHERE status='confirmed' AND hidden IS NULL AND kind!='knowledge'"),
                       "inferred": q("SELECT count(*) FROM memories WHERE status='inferred' AND hidden IS NULL"),
                       "life": q("SELECT count(*) FROM memories WHERE kind='memory' AND hidden IS NULL"),
                       "learned": q("SELECT count(*) FROM memories WHERE kind='knowledge' AND hidden IS NULL")}
        f["entities"] = q("SELECT count(*) FROM entities")
        f["documents"] = q("SELECT count(*) FROM learn_jobs WHERE status='done'")
        first, last, n = db.execute("SELECT min(ts), max(ts), count(*) FROM turns").fetchone()
        day = lambda t: time.strftime("%Y-%m-%d", time.localtime(t)) if t else None   # noqa: E731
        f["experience"] = {"turns": n, "episodes": q("SELECT count(*) FROM episodes"), "first": day(first), "latest": day(last)}
        f["learning"] = mem_gaps.learning_stats(learning)
        try:   # photos the owner approved (Samsung SSD); left out if the drive isn't there
            ps = photos.summary()
            labels = {c["id"]: c["label"] for c in ps["categories"]}
            f["photos"] = {labels[c]: v["approved"] for c, v in ps["counts"].items() if v["approved"]}
        except Exception:  # noqa: BLE001
            pass
        return selfmodel.build(f)

    @app.get("/api/skills")
    def skills_report(days: float = 30.0):
        """Stage 6a: repeated procedures and skill candidates from the turn records (report only)."""
        return skills.report(wslog.records(days))

    @app.get("/api/workspace")
    def workspace_report(days: float = 1.0, limit: int = 20):
        """Stage 1a: how recent turns were handled (routes, memory ids, timings; never message text)."""
        return {"summary": wslog.summary(days), "recent": wslog.recent(limit)}

    @app.get("/api/tools")
    async def tools_report(limit: int = 50):
        """What tools Echo has, the settings, and the latest uses (no page text)."""
        return {"settings": permissions.load_settings(tools_cfg),
                "tools": {k: {"does": v[0], "risk": v[1], "asks_first": v[2]} for k, v in permissions.CATALOGUE.items()},
                "recent": tool_audit.recent(limit)}
    app.state.store = store


    # Echo listens for the owner's voice now and then (the owner, 2026-10-31: "he swaps the owner with the loved one"): his profile came
    # from studio takes, and the room mic scored him only 0.30-0.44. Room-mic prints teach it the room:
    #  - a phrase that is confidently the owner adds itself, at most once every AUTO_EVERY_S;
    #  - an unclear phrase that sounds most like the owner makes Echo ask "Is that you, the owner?" (at most every ASK_EVERY_S);
    #    "yes" adds it. Only the owner's profile ever grows this way (the loved one's only with her own consent, on /voices.html).
    voice = {"candidate": None, "check": None, "asked_at": 0.0, "auto_at": 0.0, "last": None,
             "who": None, "confirmed_until": 0.0}
    # Who I'm talking with stays known for the conversation (the owner, 2026-10-31: "don't ask constantly if I already
    # confirmed once"): once someone is recognised, says "This is …" or answers "yes", an unclear phrase is still them
    # until STICKY_S of quiet or a voice that clearly is someone else; after a "yes", no "Is that you?" for CONFIRMED_S.
    STICKY_S, CONFIRMED_S = 3600, 12 * 3600
    AUTO_EVERY_S, ASK_EVERY_S, AUTO_SCORE, AUTO_GAP = 6 * 3600, 30 * 60, 0.82, 0.20

    async def identify_speaker(audio) -> dict:
        if not speakers.profiles or not speakers.available:
            return {}
        try:
            r = await asyncio.to_thread(speakers.identify, audio)
            log.info("speaker %s %s", r["speaker"], r["scores"])   # scores only (no words), to tune the thresholds
            emb, now = r.pop("emb", None), time.time()
            if emb is not None:
                voice["last"] = {"emb": emb, "at": now, "scores": r.get("scores", {})}   # for "This is the owner/the loved one"
            if emb is not None and r.get("best") == "owner":
                if r["speaker"] == "owner" and r["score"] >= AUTO_SCORE and r["gap"] >= AUTO_GAP \
                        and now - voice["auto_at"] >= AUTO_EVERY_S:
                    n = await asyncio.to_thread(speakers.add_live, "owner", emb, "auto")
                    voice["auto_at"] = now
                    log.info("voice: room print added for owner (auto), %d live", n)
                elif r["speaker"] == "unknown":
                    voice["candidate"] = {"emb": emb, "at": now}
            return {"speaker": r["speaker"], "speaker_score": r["score"]}
        except Exception as e:   # never let this break listening
            log.warning("speaker check failed: %s", type(e).__name__)
            return {}

    @app.post("/api/stt")
    async def speech_to_text(request: Request, mode: str = "direct", debug: bool = False, via: str = "", user: str = ""):
        if via == "tablet":
            note_tablet(user)
        body = await request.body()
        if len(body) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "audio too large")
        try:
            audio = await asyncio.to_thread(decode_audio, body)
            # who's talking, worked out alongside the transcript (CPU vs GPU); only returned with text that's kept
            text, who = await asyncio.gather(stt.transcribe(audio), identify_speaker(audio))
        except STTError as e:
            raise HTTPException(400, str(e))
        text = fix_names(text)    # "Laurie" is the loved one
        try:   # names Echo knows, heard slightly wrong ("Kosmo" -> "Milo"): core/heardfix.py; only counts are logged, never the words
            text, n_fixed = heardfix.fix_heard(text, store.db)
            if n_fixed:
                log.info("heard fix: %d name(s) corrected", n_fixed)
        except Exception as e:  # noqa: BLE001
            log.warning("heard fix skipped: %s", type(e).__name__)
        log.info("stt ok mode=%s seconds=%.1f", mode, len(audio) / 16000)  # transcript deliberately not logged
        if os.environ.get("ECHO_LOG_TRANSCRIPTS") == "1":  # opt-in, for supervised testing only
            log.info("TEST transcript mode=%s: %r", mode, text)
        if mode == "wake":
            woke, command = detect_wake(text)
            # Without the wake phrase the transcript is discarded and never returned.
            out = {"wake": woke, "command": command, **who} if woke else {"wake": False}
            if debug:  # the owner explicitly turned on "Show what I hear" in the window
                out["heard"] = text
            return out
        if mode == "conversation":  # follow-up turn after "Hey Echo": no wake word needed
            if is_noise_transcript(text):
                return {"text": ""}
            return {"text": text, "end": detect_end(text), **who}
        return {"text": text, **who}

    @app.get("/health")
    async def health():
        return {"core": "ok", "llm": await backend.health(), "memories": len(store.all()),
                "stt": {"backend": stt.name, "ready": stt_ready["ok"],
                        "fallbacks_to_whisper": getattr(stt, "fallbacks", 0)}}

    # ---- memory API (used by the "What I remember" panel) ----
    @app.get("/api/memory")
    def list_memory():   # learned passages are listed per document on My memories → Learn, not here
        return [m.model_dump() for m in store.all() if m.kind != "knowledge"]

    # ---- learning from documents and web pages (memory/learn.py) ----
    @app.get("/api/learn")
    def learn_jobs():
        return learner.jobs()

    @app.post("/api/learn/file")
    async def learn_file(request: Request, name: str, title: str = ""):
        body = await request.body()
        try:
            jid = await asyncio.to_thread(learner.add_file, name, body, title)
        except (ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e))
        return {"job": jid}

    @app.post("/api/learn/web")
    async def learn_web(body: dict):
        try:
            jid = await asyncio.to_thread(learner.add_web, str(body.get("url", "")).strip(), str(body.get("title", "")))
        except (ValueError, RuntimeError, httpx.HTTPError) as e:
            raise HTTPException(400, str(e) or type(e).__name__)
        return {"job": jid}

    @app.post("/api/learn/{jid}/forget")
    def learn_forget(jid: int):
        return {"hidden": learner.forget(jid)}

    @app.post("/api/learn/{jid}/restore")
    def learn_restore(jid: int):
        return {"restored": learner.restore(jid)}

    @app.post("/api/memory")
    def add_memory(m: Memory):
        saved, dup = store.add(m.model_copy(update={"source": "owner:panel"}))
        check_conflicts_later(saved, dup)
        return saved.model_dump() | {"duplicate": dup}

    # Echo's friendly greetings (echolink/greet.py): the Mac window's own switches, one per person (renderer/greetings.html)
    @app.get("/api/greetings")
    def greetings_state():
        return {w: greetings.is_on(ROOT, w) for w in ("loved_one", "owner")}

    @app.post("/api/greetings")
    async def greetings_switch(request: Request):
        b = await request.json()
        if not isinstance(b, dict) or b.get("who") not in ("loved_one", "owner") or not isinstance(b.get("on"), bool):
            raise HTTPException(400, "bad request")
        greetings.set_on(ROOT, b["who"], b["on"])
        return {w: greetings.is_on(ROOT, w) for w in ("loved_one", "owner")}

    @app.patch("/api/memory/{mid}")
    def patch_memory(mid: int, p: MemoryPatch):
        m = store.correct(mid, p.content) if p.content else store.get(mid)
        extra = {f: getattr(p, f) for f in LIFE_FIELDS if getattr(p, f) is not None}
        if m and (p.kind or p.status or extra):
            m = store.update(mid, kind=p.kind, status=p.status, **extra)
        if not m:
            raise HTTPException(404)
        return m.model_dump()

    @app.delete("/api/memory/{mid}")
    def forget_memory(mid: int):
        """Forget = hide: Echo stops using it; it's kept and can be restored (the owner, 2026-10-31)."""
        if not store.forget(mid):
            raise HTTPException(404)
        return {"forgotten": mid, "hidden": True}

    @app.post("/api/memory/{mid}/erase")
    def erase_memory(mid: int, body: dict = Body(default={})):
        """Really delete a memory that is already hidden (second step after forgetting). Needs {"confirm": <its id>} so it can't happen by a stray click."""
        if body.get("confirm") != mid:
            raise HTTPException(400, "send {\"confirm\": <the memory's id>} to erase it for good")
        res = store.erase(mid)
        if res is None:
            raise HTTPException(404, "only a forgotten (hidden) memory can be erased")
        return res

    @app.get("/api/memory/hidden")
    def list_hidden():
        return [m.model_dump() for m in store.hidden()]

    @app.post("/api/memory/{mid}/restore")
    def restore_memory(mid: int):
        m = store.restore_hidden(mid)
        if not m:
            raise HTTPException(404)
        return m.model_dump()   # its meaning vector was kept, so search by meaning finds it again at once

    @app.get("/api/memory/{mid}/history")
    def memory_history(mid: int):
        return store.history(mid)

    # ---- Level 2: people, places, things and facts (memory/entities.py) ----
    @app.get("/api/entities")
    def list_entities():
        return ents.list()

    @app.get("/api/about")
    def about(name: str):
        """Everything about one person/place/thing: /api/about?name=the loved one"""
        if not (a := ents.about(name)):
            raise HTTPException(404, "I don't know anyone or anything by that name yet")
        return a

    @app.get("/api/entities/{eid}")
    def get_entity(eid: int):
        if not (a := ents.about(eid)):
            raise HTTPException(404)
        return a

    # ---- consolidation (memory/consolidate.py) ----
    @app.post("/api/memory/consolidate")
    async def consolidate_now():
        return await asyncio.to_thread(run_consolidation)

    @app.get("/api/memory/consolidation")
    def consolidation_report():
        return {"last": json.loads(store.get_meta("consolidation_last", "{}")),
                "problem": json.loads(store.get_meta("consolidation_problem", "") or "null")}

    @app.get("/api/memory/repeats")
    def memory_repeats():
        return consolidate.repeats(store)

    @app.get("/api/memory/{mid}/related")
    def memory_related(mid: int):
        return consolidate.related(store, mid)

    # ---- Level 1: originals and episodes (memory/archive.py) ----
    @app.get("/api/archive/status")
    def archive_status():
        return archive.status(store)

    @app.get("/api/episodes")
    def list_episodes(since: float = 0.0, until: float | None = None, limit: int = 100):
        return archive.episodes(store, since, until, min(limit, 1000))

    @app.get("/api/episodes/{eid}")
    def get_episode(eid: int):
        if not (e := archive.episode(store, eid)):
            raise HTTPException(404)
        return e

    @app.get("/api/turns/{tid}/episode")
    def turn_episode(tid: int):
        if not (e := archive.episode_for_turn(store, tid)):
            raise HTTPException(404, "not in an episode yet (the conversation may still be going)")
        return e

    @app.get("/api/memory/conflicts")
    def list_conflicts():
        return store.open_conflicts()

    @app.post("/api/memory/conflicts/{cid}")
    def resolve_conflict(cid: int, body: ConflictIn):
        if not store.resolve_conflict(cid, body.action):
            raise HTTPException(404)
        return {"resolved": cid, "action": body.action}

    weather_win = {"at": 0.0}   # when the Mac's weather window was last opened (not reopened within 3 minutes)

    # ---- the weather page on the Mac (renderer/weather.html): NOAA conditions, week and radar, opened on the right half when he asks ----
    @app.get("/api/weather")
    async def weather_card():
        try:
            return await asyncio.to_thread(noaa.get)
        except Exception:  # noqa: BLE001  (NOAA unreachable: the other forecast service, so the page is never blank)
            try:
                from echolink import panel as _panel
                return await asyncio.to_thread(_panel.weather)
            except Exception:  # noqa: BLE001
                raise HTTPException(503, "The weather service can't be reached right now.")

    sky_win = {"at": 0.0}   # when the Mac's sky chart window was last opened (not reopened within 3 minutes)

    @app.get("/api/sky")
    async def sky_chart(view: str = "auto"):
        """The sky over home now (core/skychart.py) + the NASA skywatching events Echo last read (tools.LAST_SKY) for renderer/sky.html."""
        from core import skychart
        data = await asyncio.to_thread(skychart.sky_now, None, view if view in ("auto", "evening", "dawn") else "auto")
        ls = tools.LAST_SKY if time.time() - tools.LAST_SKY.get("at", 0) < 6 * 3600 else {}
        data["events"] = ls.get("events", [])
        data["events_url"] = ls.get("url", "https://science.nasa.gov/skywatching/")
        data["events_title"] = ls.get("title", "NASA Skywatching")
        return data

    @app.get("/api/weather/radar")
    async def weather_radar():
        def get():
            w = noaa.get(with_alerts=False)
            r = httpx.get(w["radar"]["image"], headers=noaa.UA, timeout=20, follow_redirects=False)
            if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) > 3_000_000:
                raise RuntimeError("radar unavailable")
            return r
        try:
            r = await asyncio.to_thread(get)
        except Exception:  # noqa: BLE001
            raise HTTPException(502, "radar unavailable")
        return Response(r.content, media_type=r.headers["content-type"], headers={"Cache-Control": "max-age=120"})

    # ---- NewTricks plugins (core/plugins.py): list, load, offload. Changing needs the x-echo-admin header, so a web page can't do it ----
    plugins.restore()

    def _plugin_admin(x_echo_admin: str):
        if x_echo_admin != "1":
            raise HTTPException(403, "Not allowed.")

    # ---- Echo Evolve (evolve/): status for its plugin + on/off, kill switch, PIN-gated resume ----
    from evolve import routes as evolve_routes, status as evolve_status
    plugins.set_evolve_provider(lambda: evolve_status.build())
    from core import watchview, watchcontrol
    plugins.set_watch_provider(lambda cam="": watchview.snapshot(ROOT, cam=cam))
    from core import church as church_info
    plugins.set_church_provider(lambda: church_info.snapshot(ROOT))
    from core import digestview
    plugins.set_digest_provider(lambda: digestview.snapshot(ROOT))
    plugins.set_watch_controller(lambda a: watchcontrol.apply({k: v for k, v in a.items() if k != "cam"}, ROOT, None, str(a.get("cam", "") or "")))
    from evolve import control as evolve_control
    plugins.set_evolve_controller(evolve_control.apply)
    from evolve import recovery as evolve_recovery
    plugins.set_evolve_recover(lambda pin_code: evolve_recovery.resume_from_screen(pin_code, source="plugin screen (tablet or Mac)"))
    def evolve_add_memory(text: str, conf: float, source: str) -> int:
        """The one way Echo Evolve research reaches memory: the owner accepted a candidate with his PIN. Always 'inferred' (never confirmed), source says it is unverified research."""
        saved, _dup = store.add(Memory(content=text[:2000], kind="fact", status="inferred", confidence=conf, source=source[:200]))
        return saved.id
    def evolve_add_lesson(text: str, source: str) -> int:
        """A reply rule the owner approved (twice, with his PIN) from Echo Evolve's measurements: goes in through Echo's own trainer, can be switched off like any lesson."""
        trainer.add_lesson(text, None)
        items = trainer.lessons()
        items[-1].update(source=source, taught_by="Echo Evolve measurement, approved by the owner")
        trainer._save_lessons(items)
        return items[-1]["id"]
    evolve_routes.register(app, memory_adder=evolve_add_memory, lesson_adder=evolve_add_lesson)
    from evolve import decide as evolve_decide
    def evolve_insight(iid: int, action: str) -> dict:
        """Phase 6: the owner's PIN-checked decision on one dream insight (evolve/decide.py kind 'insight'). Snapshot first so it can be rolled back."""
        try:
            insights_mod.snapshot(store.db, label=f"before {action} {iid}")
            if action == "approve":
                insights_mod.approve(store.db, iid, "owner")
                return {"ok": True, "why": "approved: Echo may mention it as a thought when its memories come up"}
            return {"ok": bool(insights_mod.retire(store.db, iid, "owner")), "why": "rejected"}
        except (ValueError, OverflowError, PermissionError) as e:
            return {"ok": False, "why": str(e)[:120]}
    plugins.set_evolve_decide(lambda kind, item_id, action, pin_code: evolve_decide.run(kind, item_id, action, pin_code, memory_adder=evolve_add_memory, lesson_adder=evolve_add_lesson, insight_decider=evolve_insight))

    @app.get("/api/plugins")
    async def plugins_view(refresh: bool = False):
        if refresh:
            await asyncio.to_thread(plugins.refresh)
        return plugins.view(await asyncio.to_thread(towerstatus.get))

    @app.get("/api/tower")
    async def tower_view():
        return await asyncio.to_thread(towerstatus.get)

    @app.post("/api/plugins/refresh")
    async def plugins_refresh(x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        await asyncio.to_thread(plugins.refresh)
        return plugins.view(await asyncio.to_thread(towerstatus.get))

    @app.post("/api/plugins/{pid}/load")
    async def plugins_load(pid: str, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        try:
            m = await asyncio.to_thread(plugins.load, pid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        warm_after_plugin_change()
        return plugins.view(await asyncio.to_thread(towerstatus.get)) | {"unloaded": m.get("unloaded", [])}

    def warm_after_plugin_change() -> None:
        """A plugin change alters Echo's prompt; read it now in the background so the next message isn't the one that waits for it."""
        asyncio.get_event_loop().create_task(keep_warm(reread, lambda: last_turn["at"], "plugin change", Preempted))      # retried when it is quiet if a conversation stops it

    @app.post("/api/plugins/{pid}/offload")
    async def plugins_offload(pid: str, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        await asyncio.to_thread(plugins.offload, pid)
        warm_after_plugin_change()
        return plugins.view(await asyncio.to_thread(towerstatus.get))

    @app.post("/api/plugins/{pid}/enable")
    async def plugins_enable(pid: str, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        if not plugins.set_enabled(pid, True):
            raise HTTPException(404, "That plugin isn't loaded.")
        return plugins.view(await asyncio.to_thread(towerstatus.get))

    @app.post("/api/plugins/{pid}/disable")
    async def plugins_disable(pid: str, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        if not plugins.set_enabled(pid, False):
            raise HTTPException(404, "That plugin isn't loaded.")
        return plugins.view(await asyncio.to_thread(towerstatus.get))

    # The Mac: a plugin's page opens on the RIGHT half (Echo stays on the left with the plugin card). Its return arrow closes it.
    PANE: dict = {}

    @app.post("/api/plugins/{pid}/page")
    async def plugins_page(pid: str, request: Request, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        screen = str((await request.json()).get("screen", ""))
        if not (screen == "" or plugins.SCREEN_OPEN.fullmatch(screen)) or not plugins.ui_entry(pid) or not plugins.ui_file(pid, plugins.ui_entry(pid)):
            raise HTTPException(404, "That plugin has no page to open.")
        if plugins.pane_blocked(pid):
            raise HTTPException(409, "Another plugin is loaded, so this pane stays closed. Unload the other plugin(s) to open it; its alerts keep working meanwhile.")
        return {"opened": await open_plugin_pane(pid, screen)}

    async def open_plugin_pane(pid: str, screen: str) -> bool:
        """Open a plugin's pane (its card, or one of its screens) on the right of the Mac screen."""
        if plugins.pane_blocked(pid):
            return False
        await asyncio.to_thread(browser.close_window_with, "/plugin.html")
        url = f"http://127.0.0.1:{cfg.server.port}/plugin.html?id={pid}" + (f"&screen={urllib.parse.quote(screen, safe='')}" if screen else "")
        width = plugins.card_width(pid)
        ok = await asyncio.to_thread(browser.run, browser.Action(say="", url=url, width=width or None))
        PANE.clear()
        if ok:
            await asyncio.to_thread(browser.place_pane, width or 0.5)       # exact place, whatever Chrome remembered
            PANE.update({"id": pid, "width": width or 0.5})      # Echo's window reads this and moves his ring left when the pane is wider than half
        return bool(ok)

    @app.post("/api/plugins/{pid}/say")
    async def plugins_say(pid: str, request: Request, x_echo_admin: str = Header("")):
        """A suggestion tapped on the plugin card: Echo's open window sends it as if typed (the card only offers its own suggestions)."""
        _plugin_admin(x_echo_admin)
        text = str((await request.json()).get("text", "")).strip()[:500]
        if not text or pid not in plugins._loaded() or not windows:
            raise HTTPException(409, "Echo's window isn't open.")
        if not plugins.may_say(pid, text):
            raise HTTPException(400, "That isn't something this plugin may say to Echo.")
        await windows[-1].send_json({"type": "plugin_say", "text": text})
        return {"sent": True}

    @app.post("/api/plugins/{pid}/speak")
    async def plugins_speak(pid: str, request: Request, x_echo_admin: str = Header("")):
        """A plugin screen asks Echo's open window to read an answer aloud (his Speak setting and voice apply). Only a loaded plugin, only text (no links or markdown), never a way to make him say anything he was not given."""
        _plugin_admin(x_echo_admin)
        text = str((await request.json()).get("text", "")).strip()[:2500]
        if not text or pid not in plugins._loaded() or not windows:
            raise HTTPException(409, "Echo's window isn't open.")
        await windows[-1].send_json({"type": "plugin_speak", "text": tidy_for_voice(text)})
        return {"spoken": True}

    # ---- a plugin asks Echo to phone a store (Meal Planner): the plugin's manifest names the numbers; Echo Link checks its own approved list again ----
    async def _echolink_admin(method: str, path: str, body: dict | None = None) -> dict:
        import httpx
        try:
            async with httpx.AsyncClient(timeout=20) as cli:
                r = await cli.request(method, f"http://127.0.0.1:8772{path}", json=body, headers={"x-echo-admin": "1"})
        except Exception:  # noqa: BLE001
            raise HTTPException(503, "Echo Link isn't running, so Echo can't make the call.")
        if r.status_code >= 400:
            try:
                msg = r.json().get("detail") or r.json().get("error")
            except Exception:  # noqa: BLE001
                msg = None
            raise HTTPException(r.status_code, str(msg or "The call could not be set up."))
        return r.json()

    @app.post("/api/plugins/{pid}/phone/plan")
    async def plugin_phone_plan(pid: str, request: Request, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        b = await request.json()
        num = re.sub(r"\D", "", str(b.get("number", "")))[-10:]
        if pid not in plugins._loaded() or not num or num not in [re.sub(r"\D", "", n)[-10:] for n in plugins.phone_numbers(pid)]:
            raise HTTPException(403, "This plugin may not ask Echo to call that number.")
        return await _echolink_admin("POST", "/admin/stockcall/plan", {"number": b.get("number"), "items": b.get("items")})

    @app.post("/api/plugins/{pid}/phone/{cid}/{op}")
    async def plugin_phone_op(pid: str, cid: str, op: str, request: Request, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        if pid not in plugins._loaded() or not plugins.phone_numbers(pid) or op not in ("start", "end") or not re.fullmatch(r"[0-9a-f]{12}", cid):
            raise HTTPException(403, "Not allowed.")
        body = {"approved": True} if op == "start" else None
        return await _echolink_admin("POST", f"/admin/stockcall/{cid}/{op}", body)

    @app.get("/api/plugins/{pid}/phone/{cid}")
    async def plugin_phone_status(pid: str, cid: str, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        if pid not in plugins._loaded() or not plugins.phone_numbers(pid) or not re.fullmatch(r"[0-9a-f]{12}", cid):
            raise HTTPException(403, "Not allowed.")
        return await _echolink_admin("GET", f"/admin/stockcall/{cid}")

    accum_pending: dict = {}      # an onboarding action waiting for "I understand" (the warning about the original user's data)
    ACK_YES = re.compile(r"^\W*(?:i understand|yes,? i understand|i understand,? add to the original|yes|go ahead)\b", re.I)
    ACK_NO = re.compile(r"^\W*(?:cancel|no|nope|keep (?:the )?original.*|cancel,? keep.*)\b", re.I)

    async def accum_run(cmd: dict, speaker: str | None, ack: bool, is_phone: bool) -> dict:
        try:
            if cmd["kind"] == "trainer":
                s = accum.get(cmd.get("who") or accumulator_mod.ORIGINAL)
                accum.guard(s["slug"], f"{cmd['which']}_trainer", ack, speaker or "")
                if is_phone:
                    return {"say": f"The {cmd['which'].title()} Trainer runs on the Mac, or in the Collector app on the phone. I'll open it for {s['name']} on the Mac when you ask there."}
                url = f"http://127.0.0.1:{cfg.server.port}/studio.html?subject={urllib.parse.quote(s['slug'])}&v={int(time.time())}"
                await asyncio.to_thread(browser.run, browser.Action(say="", url=url))
                return {"say": f"Opening the {cmd['which'].title()} Trainer for {s['name']}. Their recordings go into their own vault."}
            return {"say": await asyncio.to_thread(accum.handle_command, cmd, speaker, ack)}
        except accumulator_mod.NeedsAck as e:
            accum_pending.update(cmd=cmd, at=time.time())
            w = e.warning
            return {"say": f"{w['title']}. {w['text']} Say \"{w['ok']}\" to go on, or say cancel."}
        except accumulator_mod.AccError as e:
            return {"say": str(e)}

    ACK_PREFIX = re.compile(r"^\W*i understand,? add to the original\W+(?P<rest>.{3,120})$", re.I)      # the plugin's warning dialog sends its acknowledgement together with the action

    async def accum_turn(text: str, speaker: str | None, heard_how: str, is_phone: bool) -> dict | None:
        if speaker == "loved_one" and (c0 := accumulator_mod.parse(ACK_PREFIX.sub(lambda m: m.group("rest"), text))) and c0["kind"] != "stop":
            return {"say": "The Echo Accumulator is set up from the owner's tablet."}          # the owner, 2026-11-25: onboarding is his alone (anyone may still stop an interview they are in)
        if (m := ACK_PREFIX.match(text)) and (cmd := accumulator_mod.parse(m.group("rest"))):
            accum_pending.clear()
            return await accum_run(cmd, speaker, True, is_phone)
        if accum_pending.get("cmd") and time.time() - accum_pending["at"] < 300:
            if ACK_NO.match(text):
                accum_pending.clear()
                return {"say": "Okay, I left the original as it is."}
            if ACK_YES.match(text):
                cmd = accum_pending.pop("cmd")
                return await accum_run(cmd, speaker, True, is_phone)
        cmd = accumulator_mod.parse(text)
        if cmd:
            return await accum_run(cmd, speaker, False, is_phone)
        if accum.active:
            r = await asyncio.to_thread(accum.answer, text, speaker, heard_how)
            if not r:
                return None
            say = r["say"]
            ff = r.get("followup_for")
            if ff and not r["done"] and accum.active and accum.active["count"] % 2 == 0 and len(ff[1]) > 60:      # now and then, a real follow-up to what was said
                try:
                    out = await asyncio.wait_for(backend.chat([
                        {"role": "system", "content": "You are a warm, curious interviewer. Reply with ONE short follow-up question about what the person just said (at most 18 words). No preamble, no advice."},
                        {"role": "user", "content": f"Question: {ff[0]}\nAnswer: {ff[1][:600]}"}]), timeout=8)
                    q2 = re.sub(r"\s+", " ", (out.text or "").strip())
                    if q2.endswith("?") and 8 < len(q2) < 160 and q2.count("?") == 1:
                        accum.use_followup(q2)
                        say = f"{r.get('lead') or 'Thank you.'} {q2}"
                except Exception:  # noqa: BLE001  (the next question from the bank is asked as it was)
                    pass
            return {"say": say}
        return None

    @app.get("/api/speed")
    def speed_status():
        """The speed lock: is everything we fixed still as it was? (core/speedlock.py; baseline config/speed_lock.json)"""
        speed_state["last"] = speedlock.check()
        return {**speed_state["last"], "turn_warm": True, "locked_switches": sorted(speedlock.LOCKED_SWITCHES), "emergency_off": speedlock.emergency_off()}

    @app.get("/api/accumulator/snapshot")
    def accumulator_snapshot():
        return accum.snapshot()

    async def topic_open(pid: str, sock, is_phone: bool) -> dict | None:
        """Load the plugin (the oldest steps aside when too many are on), tell the window, and open its pane: the tablet's side pane, or the Mac's right half."""
        od = await asyncio.to_thread(plugins.open_topic, pid)
        if not od:
            return None
        msg = {"type": "plugin_ondemand", "id": od["id"], "name": od["name"], "unloaded": [u["name"] for u in od["unloaded"]]}
        if not od["was_loaded"]:
            warm_after_plugin_change()          # the prompt changed (a plugin came or another stepped aside): re-read it in the background so the NEXT message is quick
            await sock.send_json(msg)
        if is_phone:
            await sock.send_json({"type": "panel", "kind": "plugin", "id": pid, "screen": ""})
        else:
            await open_plugin_pane(pid, "")
        return od

    async def send_alert(a: dict) -> int:
        """A plugin alert ("an email from Dr. Smith", "a text from the loved one", "your appointment starts in 10 minutes"): to Echo's open window(s) and the owner's tablet. Echo reads it aloud in his normal voice.
        Anything that looks like the loved one's school work never reaches the owner (same rule as everywhere else)."""
        from core import privacy
        if privacy.is_private(a.get("title", "") + " " + a.get("text", "")):
            return 0
        msg = {"type": "alert", **{k: a[k] for k in ("title", "text", "source", "level", "plugin") if k in a}}
        n = 0
        for ws in list(windows) + list(phone_socks.get("owner", [])):
            try:
                await ws.send_json(msg)
                n += 1
            except Exception:  # noqa: BLE001
                pass
        return n

    async def plugin_watcher():
        """Every few seconds: which loaded plugins want their watch tool run now (new mail, texts, events)? Run it off the main loop and deliver what it found."""
        await asyncio.sleep(20)
        while True:
            try:
                await asyncio.to_thread(plugins.sweep_idle, {PANE.get("id")} if PANE else set())      # plugins loaded on demand and idle for a while go away
                for pid in plugins.watch_due(time.time()):
                    for a in await asyncio.to_thread(plugins.watch_run, pid, time.time()):
                        await send_alert(a)
            except Exception as e:  # noqa: BLE001
                log.warning("plugin watcher: %s", type(e).__name__)
            await asyncio.sleep(10)
    app.state.plugin_watcher = plugin_watcher

    FDA_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"

    @app.post("/api/plugins/{pid}/open-settings")
    async def plugins_open_settings(pid: str, x_echo_admin: str = Header("")):
        """Open the Mac's Full Disk Access page (a plugin that reads Messages needs it). One fixed address, only for a loaded plugin that declared it needs it."""
        _plugin_admin(x_echo_admin)
        if pid not in plugins._loaded() or "settings:full-disk-access" not in plugins._permissions(pid):
            raise HTTPException(400, "That isn't something this plugin may open.")
        await asyncio.to_thread(subprocess.run, ["open", FDA_URL], timeout=10)
        return {"opened": True}

    SAVE_DIR = Path.home() / "Documents" / "Echo Creations"
    SAVE_EXT = {"text": (".svg", ".md", ".txt", ".html"), "png": (".png",)}

    @app.post("/api/plugins/{pid}/save")
    async def plugins_save(pid: str, request: Request, x_echo_admin: str = Header("")):
        """A plugin screen saves something the person made (Creative Studio) into Documents/Echo Creations/<plugin>/ on this Mac: a plain, safe file name, only a few
        file types, never overwriting (a number is added), 8 MB at most, and only for a loaded plugin."""
        _plugin_admin(x_echo_admin)
        b = await request.json()
        kind = str(b.get("kind", "text")); data = b.get("data", "")
        if pid not in plugins._loaded() or kind not in SAVE_EXT or not isinstance(data, str) or not data:
            raise HTTPException(400, "That can't be saved.")
        name = re.sub(r"[^A-Za-z0-9 _.-]+", "", str(b.get("name", "creation"))).strip(" .")[:60] or "creation"
        stem, dot, ext = name.rpartition(".")
        if not dot or "." + ext.lower() not in SAVE_EXT[kind]:
            raise HTTPException(400, "That file type isn't allowed here.")
        if kind == "png":
            try:
                raw = base64.b64decode(data.split(",", 1)[-1], validate=True)
            except Exception:  # noqa: BLE001
                raise HTTPException(400, "That picture couldn't be read.")
            if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                raise HTTPException(400, "That isn't a PNG picture.")
        else:
            raw = data.encode("utf-8")
        if len(raw) > 8_000_000:
            raise HTTPException(413, "That is too big to save.")
        d = SAVE_DIR / re.sub(r"[^a-z0-9-]", "", pid)
        d.mkdir(parents=True, exist_ok=True)
        path, n = d / f"{stem}.{ext.lower()}", 1
        while path.exists():
            n += 1
            path = d / f"{stem} {n}.{ext.lower()}"
        path.write_bytes(raw)
        return {"saved": str(path.relative_to(Path.home())), "bytes": len(raw)}

    @app.post("/api/plugins/close-page")
    async def plugins_close_page(x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        n = await asyncio.to_thread(browser.close_window_with, "/plugin.html")
        PANE.clear()
        return {"closed": n}

    @app.get("/api/plugins/pane")
    async def plugins_pane():
        """Which plugin pane is open and how much of the screen it takes (0.5 = the normal half). Echo's window shifts its content left for a wider one."""
        if not PANE:
            return {"open": False, "width": 0.5}
        if not await asyncio.to_thread(browser.window_open, "/plugin.html"):
            PANE.clear()          # the window was closed by hand
            return {"open": False, "width": 0.5}
        return {"open": True, "id": PANE["id"], "width": PANE["width"]}

    # A plugin's own screens (served from its folder, so offloading removes them) and the few things a screen may ask its host for.
    @app.get("/api/plugins/sdk.js")
    def plugins_sdk():
        return Response((ROOT / "renderer" / "newtricks-sdk.js").read_bytes(), media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})

    def _watch_cam(cam: str) -> str:
        """A camera name from a request: "" = the front camera; anything that is not 1-12 lowercase letters/digits is refused (it never falls back to another camera)."""
        cam = (cam or "").strip().lower()
        if cam and not re.fullmatch(r"[a-z0-9]{1,12}", cam):
            raise HTTPException(400, "Bad camera.")
        return cam

    @app.get("/api/watch/image/{name}")
    def watch_image(name: str, cam: str = ""):
        """A camera picture for the Home plugin's screens: a plain .jpg filename inside data/watch/snaps or alerts (or that camera's own folders), nothing else."""
        from core import watchview
        cam = _watch_cam(cam)
        p = watchview.image_path(name, ROOT, cam)
        if p is None:
            raise HTTPException(404, "No such picture.")
        if name == "live.jpg":
            try:
                (ROOT / "data" / f"watch{'-' + cam if cam else ''}" / "live.watch").touch()       # tells the camera service somebody is watching: it then writes the live picture about 6 times a second
            except OSError:
                pass
        return Response(p.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store" if name == "live.jpg" else "private, max-age=3600"})

    @app.get("/api/watch/state")
    def watch_state(cam: str = ""):
        from core import watchview
        return watchview.state(ROOT, cam=_watch_cam(cam))

    @app.post("/api/watch/control")
    async def watch_control(request: Request, x_echo_admin: str = Header("")):
        """A camera button in the Android app (arrived through Echo Link, which checked the device and its 'camera' feature). Same checks as the Home screens (core/watchcontrol.py)."""
        _plugin_admin(x_echo_admin)
        from core import watchcontrol
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Bad request.")
        body = body if isinstance(body, dict) else {}
        cam = _watch_cam(str(body.pop("cam", "") or ""))
        return await asyncio.to_thread(watchcontrol.apply, body, ROOT, None, cam)

    @app.post("/api/watch/snapshot")
    async def watch_snapshot(cam: str = "", x_echo_admin: str = Header("")):
        """A full-quality still from the camera (the camera service grabs 1080p and keeps a copy in data/watch/snapshots). Returns the JPEG."""
        _plugin_admin(x_echo_admin)
        from core import watchcontrol
        r = await asyncio.to_thread(watchcontrol.snapshot, ROOT, 12.0, _watch_cam(cam))
        if not r.get("ok"):
            raise HTTPException(504, r.get("why", "The camera couldn't take the picture."))
        return Response(r["path"].read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Snapshot-Name": r["name"]})

    @app.get("/api/watch/live")
    async def watch_live(cam: str = ""):
        """The live picture as one continuous stream (multipart/x-mixed-replace, JPEG parts): the app reads it as it arrives instead of asking for each picture.
        While it is open the camera service keeps its live video running (it watches data/watch/live.watch). Ends after 25 minutes; the app reconnects."""
        cam = _watch_cam(cam)
        live = ROOT / "data" / f"watch{'-' + cam if cam else ''}" / "live.jpg"
        marker = ROOT / "data" / f"watch{'-' + cam if cam else ''}" / "live.watch"

        async def frames():
            last, t0, next_touch = None, time.time(), 0.0
            while time.time() - t0 < 1500:
                now = time.time()
                if now >= next_touch:
                    try:
                        marker.touch()
                    except OSError:
                        pass
                    next_touch = now + 1.0
                try:
                    st = live.stat()
                    key = (st.st_mtime_ns, st.st_size)
                    if key != last:
                        data = live.read_bytes()
                        last = key
                        yield b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n"
                except OSError:
                    pass
                await asyncio.sleep(0.02)
        return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame", headers={"Cache-Control": "no-store"})

    @app.get("/api/watch/h264")
    async def watch_h264(request: Request, cam: str = "", hq: int = 0):
        """The camera's own H.264 video (passed through, not re-encoded) for the tablet's hardware video decoder. The camera service makes it on this Mac (its login never leaves it)
        and tells us its local port in data/watch[-name]/h264.port; this only relays the bytes. Ends when the viewer goes away."""
        import httpx
        cam = _watch_cam(cam)
        try:
            port = int((ROOT / "data" / f"watch{'-' + cam if cam else ''}" / "h264.port").read_text().strip())
        except (OSError, ValueError):
            raise HTTPException(503, "The camera service has no video stream yet.")

        async def relay():
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=5.0)) as c:
                    async with c.stream("GET", f"http://127.0.0.1:{port}/h264" + ("?stream=1" if hq else "")) as r:
                        if r.status_code != 200:
                            return
                        async for chunk in r.aiter_raw():
                            if await request.is_disconnected():
                                return
                            yield chunk
            except Exception:  # noqa: BLE001
                return
        return StreamingResponse(relay(), media_type="video/mp2t", headers={"Cache-Control": "no-store"})

    @app.get("/api/plugins/{pid}/ui/{rel:path}")
    def plugins_ui(pid: str, rel: str):
        hit = plugins.ui_file(pid, "ui/" + rel)
        if not hit:
            raise HTTPException(404, "Not found.")
        return Response(hit[0].read_bytes(), media_type=hit[1], headers={"Content-Security-Policy": plugins.UI_CSP,
                        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})

    @app.post("/api/plugins/{pid}/call")
    async def plugins_call(pid: str, request: Request, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        b = await request.json()
        return {"result": await asyncio.to_thread(plugins.call_tool, pid, str(b.get("tool", "")), b.get("args") or {})}

    @app.get("/api/plugins/{pid}/store")
    def plugins_store_get(pid: str, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        return plugins.store_all(pid)

    @app.put("/api/plugins/{pid}/store/{key}")
    async def plugins_store_put(pid: str, key: str, request: Request, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        try:
            plugins.store_put(pid, key, (await request.json()).get("value"))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.get("/api/plugins/{pid}/secrets")
    def plugins_secret_names(pid: str, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        return {"set": plugins.secret_names(pid)}          # names only, never values

    @app.put("/api/plugins/{pid}/secret/{name}")
    async def plugins_secret_put(pid: str, name: str, request: Request, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        try:
            plugins.secret_set(pid, name, str((await request.json()).get("value", "")))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.delete("/api/plugins/{pid}/secret/{name}")
    def plugins_secret_clear(pid: str, name: str, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        return {"cleared": plugins.secret_clear(pid, name)}

    @app.delete("/api/plugins/{pid}/data")
    def plugins_forget(pid: str, x_echo_admin: str = Header("")):
        _plugin_admin(x_echo_admin)
        return {"forgotten": plugins.forget_data(pid)}

    # ---- "What I'm keeping in mind": goals that last (renderer/goals.html, core/goals.py) ----
    @app.get("/api/goals")
    def list_goals():
        if goals_book is None:
            return {"on": False, "goals": []}
        return {"on": True, "summary": goals_book.snapshot(), "goals": [g.as_dict() for g in goals_book.all()]}

    @app.post("/api/goals/{gid}/close")
    def close_goal(gid: int, status: str = "done"):
        if goals_book is None or not goals_book.close(gid, "dropped" if status == "dropped" else "done"):
            raise HTTPException(404)
        return {"ok": True}

    @app.delete("/api/goals/{gid}")
    def delete_goal(gid: int):
        if goals_book is None or not goals_book.delete(gid):
            raise HTTPException(404)
        return {"ok": True}

    # ---- suggested life memories (renderer/memories.html) ----
    @app.get("/api/memories/candidates")
    def list_candidates():
        out = []
        for c in store.candidates("pending"):
            similar = None
            if embedder and (v := embedder.query(c["content"])):   # "I may already know this"
                ids, sims, _, _ = recall.index.search(v, 1)   # exact up to 50k memories, FAISS beyond
                similar = m.content if len(ids) and sims[0] >= 0.8 and (m := store.get(int(ids[0]))) else None
            out.append(c | {"similar": similar})
        return out

    @app.post("/api/memories/candidates/{cid}")
    def decide_candidate(cid: int, body: CandidateIn):
        if body.action == "reject":
            if not store.reject_candidate(cid):
                raise HTTPException(404)
            return {"rejected": cid}
        got = store.approve_candidate(cid, body.model_dump(exclude={"action"}, exclude_none=True))
        if not got:
            raise HTTPException(404)
        m, dup = got
        check_conflicts_later(m, dup)
        return m.model_dump() | {"duplicate": dup}

    @app.get("/api/memories/candidates/{cid}/audio")
    def candidate_audio(cid: int):
        """Play the recording a suggestion came from (only files inside the dataset's raw folder)."""
        c = store.candidate(cid)
        root = cfg.resolve(cfg.dataset_root).resolve()
        f = (root / c["source"]).resolve() if c else None
        if not f or not f.is_relative_to(root / "raw") or not f.is_file():
            raise HTTPException(404)
        return FileResponse(f)

    @app.get("/api/memories/life")
    def life_story():
        """Approved life memories, roughly in order: by period, then year."""
        order = {p: i for i, p in enumerate(mem_candidates.PERIODS)}
        mems = [m for m in store.all() if m.kind == "memory"]
        return [m.model_dump() for m in sorted(mems, key=lambda m: (order.get(m.period or "unknown", 9), m.year or 9999, m.id))]

    # ---- who's talking: voice profiles (renderer/voices.html) ----
    @app.get("/api/speakers")
    def list_speakers():
        return {"available": speakers.available, "threshold": speakers.threshold,
                "people": [speakers.info(n) for n in speakers.profiles]}

    @app.post("/api/speakers/{name}/sample")
    async def add_speaker_sample(name: str, request: Request, consent: bool = False):
        """One spoken sample for `name`'s voice profile. The person must have agreed (consent=true from the page).
        The original is kept read-only on the dataset drive (raw/speakers/<name>/) so a better model can re-learn later."""
        if not SPEAKER_NAME_RE.match(name):
            raise HTTPException(400, "bad name")
        if not consent:
            raise HTTPException(403, "the person must agree first")
        if not speakers.available:
            raise HTTPException(503, "speaker model missing")
        body = await request.body()
        if len(body) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "audio too large")
        try:
            audio = await asyncio.to_thread(decode_audio, body)
        except STTError as e:
            raise HTTPException(400, str(e))
        if len(audio) < 3 * 16000:
            raise HTTPException(400, "too short: please read the whole sentence (at least 3 seconds)")
        src = "not kept (dataset drive not connected)"
        root = cfg.resolve(cfg.dataset_root)
        if root.exists():
            import hashlib
            d = root / "raw" / "speakers" / name
            d.mkdir(parents=True, exist_ok=True)
            f = d / time.strftime("%Y%m%d-%H%M%S.wav")
            with open(f, "xb") as fh:   # never overwrite an original
                fh.write(body)
            (d / (f.stem + ".meta.json")).write_text(json.dumps(
                {"file": f.name, "sha256": hashlib.sha256(body).hexdigest(), "seconds": round(len(audio) / 16000, 1),
                 "consent": True, "at": time.time()}))
            f.chmod(0o444)
            src = f"raw/speakers/{name}/{f.name}"
        info = await asyncio.to_thread(speakers.enroll, name, [audio], [src])
        log.info("voice profile %s: %d samples", name, info["samples"])
        return info

    @app.post("/api/speakers/test")
    async def test_speaker(request: Request):
        """Say something → who does it sound like? Nothing is kept."""
        try:
            audio = await asyncio.to_thread(decode_audio, await request.body())
        except STTError as e:
            raise HTTPException(400, str(e))
        r = await asyncio.to_thread(speakers.identify, audio)
        r.pop("emb", None)   # the voice print itself stays on the server
        return r

    @app.delete("/api/speakers/{name}")
    def forget_speaker(name: str):
        """Forget a voice: the profile and the kept samples are deleted."""
        if not SPEAKER_NAME_RE.match(name):
            raise HTTPException(400, "bad name")
        found = speakers.forget(name)
        d = cfg.resolve(cfg.dataset_root) / "raw" / "speakers" / name
        if d.is_dir():
            import shutil
            for f in d.iterdir():
                f.chmod(0o644)
            shutil.rmtree(d)
            found = True
        if not found:
            raise HTTPException(404)
        return {"forgotten": name}

    @app.get("/api/memory/export", response_class=PlainTextResponse)
    def export_memory():
        return store.export_json()

    @app.post("/api/memory/backup")
    def backup_memory():
        dest = cfg.resolve(cfg.backup_dir) / time.strftime("memory-%Y%m%d-%H%M%S.sqlite")
        return {"backup": str(store.backup(dest))}

    # ---- voice recording studio ----
    def studio_call(fn, *a):
        try:
            return fn(*a)
        except StudioError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/studio/status")
    def studio_status(subject: str = ""):
        st = studio_for(subject)
        ok = st.available()
        return {"dataset_ok": ok, "dataset_root": str(st.root), "consent": st.consent() if ok else None, "subject": subject_of(subject) or accumulator_mod.ORIGINAL,
                "consent_text": CONSENT_TEXT, "stats": st.stats() if ok else None}

    @app.get("/api/studio/prompts")
    def studio_prompts(subject: str = ""):
        return list(studio_for(subject).prompts.values())

    @app.post("/api/studio/consent")
    def studio_consent(c: ConsentIn, subject: str = ""):
        return studio_call(studio_for(subject).give_consent, c.name)

    @app.post("/api/studio/session")
    def studio_session(subject: str = ""):
        return {"session": studio_call(studio_for(subject).new_session)}

    @app.post("/api/studio/take")
    async def studio_take(request: Request, session: str, prompt_id: str, custom_text: str = "", subject: str = ""):
        body = await request.body()
        if len(body) > MAX_TAKE_BYTES:
            raise HTTPException(413, "recording too large")
        st = studio_for(subject)
        qc = studio_call(st.save_take, session, body, prompt_id, custom_text)
        try:  # check what was actually said (local Whisper)
            heard = await stt.transcribe(await asyncio.to_thread(decode_audio, body))
            qc = st.add_transcript(session, qc["take"], heard)
        except (STTError, StudioError) as e:
            log.warning("studio transcript failed: %s", type(e).__name__)
        log.info("studio take saved %s/%s verdict=%s", session, qc["take"], qc.get("verdict"))
        return qc

    @app.patch("/api/studio/take/{session}/{take}")
    def studio_take_status(session: str, take: str, s: StatusIn, subject: str = ""):
        return studio_call(studio_for(subject).set_status, session, take, s.status)

    # ---- the owner's voice (separate local voice service, see tts/service.py) ----
    tts_client = httpx.AsyncClient(base_url=cfg.voice.tts_url, timeout=60)
    tablet_seen = {"at": 0.0, "who": ""}      # the last time a tablet was used (it spoke, was spoken to, or sent a message): the Mac's microphone rests while someone is on a tablet

    def note_tablet(who: str | None) -> None:
        tablet_seen.update(at=time.time(), who=str(who or "")[:20])

    @app.get("/api/tablet_active")
    def tablet_active(hold: float = 45.0):
        """Is someone using a tablet right now (within `hold` seconds)? The Mac window polls this and keeps its microphone closed meanwhile (the owner, 2026-11-19: "I am on my
        tablet, not in front of the Mac"), so the Mac doesn't hear half of the tablet conversation or answer it."""
        ago = time.time() - tablet_seen["at"]
        return {"active": ago < min(max(hold, 5.0), 300.0), "who": tablet_seen["who"], "seconds_ago": round(ago, 1) if tablet_seen["at"] else None}
    vui_client = httpx.AsyncClient(base_url=os.environ.get("ECHO_VUI_URL", "http://127.0.0.1:8768"), timeout=60)
    voice_cfg_file = Path(os.environ.get("ECHO_VOICE_CFG") or ROOT / "config" / "voice.json")      # (tests point this at their own file)
    _veng = {"at": 0.0, "cfg": {}}

    def voice_engine(channel: str = "window", user: str | None = None) -> str:
        """Which voice speaks: "qwen" (the owner's cloned voice, as before) or "vui" (Vui Nano cloned from the owner's own recordings + the spoken layer, core/spoken.py).
        From config/voice.json, re-read at most every 5 s (no restart to switch): {"engine": "qwen"} is the default for everything; {"engine_by_channel": {"tablet": "vui"}}
        tries it on one kind of listener (window | tablet | call); {"vui_users": ["owner"]} keeps it to those people (tablets know who is signed in). Anything but "vui" is the old voice."""
        if time.time() - _veng["at"] > 5:
            try:
                _veng["cfg"] = json.loads(voice_cfg_file.read_text())
            except (OSError, ValueError):
                _veng["cfg"] = {}
            _veng["at"] = time.time()
        c = _veng["cfg"]
        e = str((c.get("engine_by_channel") or {}).get(channel, c.get("engine", "qwen"))).lower()
        users = c.get("vui_users")
        if e == "vui" and isinstance(users, list) and users and (user or "").lower() not in {str(u).lower() for u in users}:
            e = "qwen"
        return e

    def voice_fillers() -> bool:
        """Spoken fillers ("Um,", "Well...") with Vui: on unless config/voice.json says {"vui_fillers": false}."""
        return bool(_veng["cfg"].get("vui_fillers", True))

    def voice_text(text: str, channel: str, vui: bool) -> str:
        """The words as the chosen voice should get them: for Vui, with the tags and fillers the moment calls for (core/spoken.py); for the old voice, none."""
        return spoken.prepare(text, channel if channel in ("window", "tablet", "call") else "window", fillers=voice_fillers()) if vui else spoken.strip_tags(text)

    @app.get("/api/tts/health")
    async def tts_health():
        try:
            return (await tts_client.get("/health", timeout=2)).json()
        except httpx.HTTPError:
            return {"ok": False, "error": "voice service not running"}

    @app.post("/api/tts")
    async def tts(body: dict):
        text = speakable(skip_code(str(body.get("text", ""))))[:600]   # emoji are for the window only; code is for the screen only
        if not text:
            raise HTTPException(400, "empty text")
        channel = str(body.get("channel", "window"))
        if channel == "tablet":
            note_tablet(body.get("user"))
        if voice_engine(channel, body.get("user")) == "vui":      # the second voice; any problem with it and the old voice speaks, so a call never goes silent
            try:
                r = await vui_client.post("/speak", json={"text": voice_text(text, channel, True)})
                if r.status_code == 200:
                    return Response(r.content, media_type="audio/wav")
            except httpx.HTTPError:
                pass
            log.warning("voice: Vui didn't answer, the old voice spoke instead")
        try:
            r = await tts_client.post("/speak", json={"text": voice_text(text, channel, False)})
        except httpx.HTTPError:
            raise HTTPException(503, "voice service not running")
        if r.status_code != 200:
            raise HTTPException(503, "voice service unavailable")
        return Response(r.content, media_type="audio/wav")

    @app.post("/api/tts/stream")
    async def tts_stream(body: dict):
        """Pass Echo's voice through as it is generated (raw 16-bit PCM). Both voices answer 24 kHz, so the Mac window, the tablets (echolink /v1/tts) and phone
        calls (echolink/callagent.py) are served the same way whichever voice speaks; "channel" ("window" | "tablet" | "call") only changes how many tags Vui gets."""
        text = speakable(skip_code(str(body.get("text", ""))))[:600]   # emoji are for the window only; code is for the screen only
        if not text:
            raise HTTPException(400, "empty text")
        channel, r = str(body.get("channel", "window")), None
        if channel == "tablet":
            note_tablet(body.get("user"))
        if voice_engine(channel, body.get("user")) == "vui":
            try:
                r = await vui_client.send(vui_client.build_request("POST", "/stream", json={"text": voice_text(text, channel, True)}), stream=True)
                if r.status_code != 200:
                    await r.aclose()
                    r = None
            except httpx.HTTPError:
                r = None
            if r is None:
                log.warning("voice: Vui didn't answer, the old voice spoke instead")
        if r is None:
            req = tts_client.build_request("POST", "/stream", json={"text": voice_text(text, channel, False)})
            try:
                r = await tts_client.send(req, stream=True)
            except httpx.HTTPError:
                raise HTTPException(503, "voice service not running")
            if r.status_code != 200:
                await r.aclose()
                raise HTTPException(503, "voice service unavailable")

        async def pump():
            try:
                async for chunk in r.aiter_raw():
                    yield chunk
            finally:
                await r.aclose()  # also closes the service stream if the window stops listening (barge-in)

        return StreamingResponse(pump(), media_type="application/octet-stream",
                                 headers={"X-Sample-Rate": r.headers.get("X-Sample-Rate", "24000")})

    # ---- face reference library ----
    def face_call(fn, *a, **k):
        try:
            return fn(*a, **k)
        except FaceError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/face/scan")
    async def face_scan():
        return await asyncio.to_thread(face_call, faces.scan)

    @app.get("/api/face/library")
    def face_library():
        return face_call(faces.summary)

    @app.patch("/api/face/{sha}/{face_i}")
    def face_review(sha: str, face_i: int, body: FaceReviewIn):
        return face_call(faces.review, sha, face_i, body.status, body.preferred, body.age_label)

    # ---- Google Photos → face staging (the owner picks photos in Google's picker; faces still need his review) ----
    gphotos = GooglePhotos(ROOT / "config" / "google-client.json", ROOT / "data" / "face-google",
                           f"http://127.0.0.1:{cfg.server.port}/api/face/google/callback", faces)

    @app.get("/api/face/google")
    def face_google():
        return {"set_up": bool(gphotos.client()), "accounts": gphotos.accounts()}

    @app.get("/api/face/google/connect")
    def face_google_connect(hint: str = ""):
        from fastapi.responses import RedirectResponse
        try:
            return RedirectResponse(gphotos.sign_in_url(hint))
        except RuntimeError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/face/google/callback", response_class=Response)
    def face_google_callback(code: str = "", state: str = "", error: str = ""):
        page = "<body style='font:18px system-ui;padding:40px'>{}</body>"
        if error or not code:
            return Response(page.format("<h2>Google sign-in was cancelled.</h2><p>You can close this tab.</p>"), media_type="text/html")
        try:
            email = gphotos.finish(code, state)
        except Exception as e:
            log.warning("google photos sign-in failed: %s", type(e).__name__)
            return Response(page.format("<h2>That didn't work.</h2><p>Close this tab and press “Connect Google Photos” again.</p>"),
                            media_type="text/html")
        log.info("google photos account connected")   # the address itself isn't logged
        import html as _html
        return Response(page.format(f"<h2>✓ Connected {_html.escape(email)}</h2><p>Echo can only see photos you pick "
                                    "yourself in Google's picker. You can close this tab.</p>"), media_type="text/html")

    @app.post("/api/face/google/pick")
    def face_google_pick(body: FacePickIn):
        if not faces.staging.is_dir():
            raise HTTPException(400, "Face staging folder not found. Is the Samsung SSD plugged in?")
        try:
            return gphotos.start(body.email, body.group, body.age)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))
        except httpx.HTTPError as e:
            log.warning("google photos picker failed: %s", type(e).__name__)
            raise HTTPException(502, "Google Photos didn't answer: check the internet, or reconnect the account")

    @app.get("/api/face/google/pick/{sid}")
    def face_google_status(sid: str):
        try:
            return gphotos.status(sid)
        except KeyError:
            raise HTTPException(404, "unknown pick")
        except httpx.HTTPError:
            raise HTTPException(502, "Google Photos didn't answer: check the internet")

    @app.delete("/api/face/google/{email}")
    def face_google_forget(email: str):
        gphotos.forget(email)
        return {"ok": True}

    # ---- photo collections Echo learns from (cats, places, nature, home, + the owner's own); learned only when approved ----
    photos = photos or PhotoLibrary(cfg.resolve(cfg.dataset_root), store, OllamaDescriber(
        cfg.llm.host, cfg.llm.model, {"temperature": cfg.llm.temperature, **cfg.llm.options}, cfg.llm.keep_alive))

    def photo_call(fn, *a, **k):
        try:
            return fn(*a, **k)
        except PhotoError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/photos")
    def photos_list():
        return photo_call(photos.summary)

    @app.post("/api/photos/scan")
    async def photos_scan():
        return await asyncio.to_thread(photo_call, photos.scan)

    @app.post("/api/photos/categories")
    def photos_add_category(body: PhotoCategoryIn):
        return photo_call(photos.add_category, body.label)

    @app.post("/api/photos/describe")
    async def photos_describe(body: PhotoDescribeIn):
        if not body.sha256:
            return photo_call(photos.describe_waiting)
        try:
            return {"description": await asyncio.to_thread(photo_call, photos.describe, body.sha256)}
        except httpx.HTTPError:
            raise HTTPException(502, "Echo's model didn't answer: try again in a moment")

    @app.patch("/api/photos/{sha}")
    def photos_review(sha: str, body: PhotoPatchIn):
        return photo_call(photos.review, sha, body.status, body.caption, body.category)

    @app.post("/api/photos/{sha}/loved_one")
    def photos_remove_loved_one(sha: str):
        return photo_call(photos.remove_loved_one, sha)

    @app.post("/api/photos/consolidate")
    async def photos_consolidate():
        """CA 2.0 Phase 4: update photo memories now (camera dates, same-day links, overview). Versioned, no deletes."""
        return await asyncio.to_thread(photo_call, photos.consolidate)

    @app.get("/api/photos/view/{name}")
    def photos_view(name: str):
        path = photo_call(photos.view_path, name)
        if not path.exists():
            raise HTTPException(404, "not found")
        return FileResponse(path, media_type="image/jpeg")

    @app.post("/api/photos/google/pick")
    def photos_google_pick(body: PhotoPickIn):
        dest = photo_call(photos.folder, body.category) / "google"
        try:
            return gphotos.start_to(body.email, dest, photos.scan)
        except RuntimeError as e:
            raise HTTPException(400, str(e))
        except httpx.HTTPError as e:
            log.warning("google photos picker failed: %s", type(e).__name__)
            raise HTTPException(502, "Google Photos didn't answer: check the internet, or reconnect the account")

    # ---- expressions from Echo Collector → Echo's face (previewed, applied only when the owner clicks) ----
    @app.get("/api/face/expressions")
    def face_expr_status():
        root = cfg.resolve(cfg.dataset_root)
        return face_expressions.status(root) if root.is_dir() else {"error": "Samsung SSD not connected"}

    @app.get("/api/face/expressions/{session}/sheet")
    def face_expr_sheet(session: str):
        pv = face_expressions.previews(cfg.resolve(cfg.dataset_root))
        if not face_expressions.SESSION_RE.match(session) or session not in pv:
            raise HTTPException(404, "no preview for that session")
        return FileResponse(pv[session] / "expressions-sheet.jpg", media_type="image/jpeg")

    @app.post("/api/face/expressions/{session}/apply")
    def face_expr_apply(session: str):
        if not face_expressions.SESSION_RE.match(session):
            raise HTTPException(400, "bad session")
        try:
            started = face_expressions.apply(cfg.resolve(cfg.dataset_root), session)
        except KeyError:
            raise HTTPException(404, "no preview for that session")
        if not started:
            raise HTTPException(409, "already working on the face")
        return face_expressions.status(cfg.resolve(cfg.dataset_root))

    @app.post("/api/face/expressions/previews")
    def face_expr_previews():
        face_expressions.make_missing_previews(cfg.resolve(cfg.dataset_root))
        return face_expressions.status(cfg.resolve(cfg.dataset_root))

    @app.get("/api/face/atlas")
    def face_atlas():
        return faces.atlas_meta() or {"available": False}

    @app.get("/api/face/atlas/frames/{name}")
    def face_atlas_frame(name: str):
        p = face_call(faces.atlas_frame, name)
        if not p.exists():
            raise HTTPException(404)
        return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/face/motion")
    def face_motion():
        return faces.motion_meta() or {"clips": []}

    @app.get("/api/face/motion/{name}")
    def face_motion_clip(name: str):
        p = face_call(faces.motion_file, name)
        if not p.exists():
            raise HTTPException(404)
        return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/face/crop/{name}")
    def face_crop(name: str):
        p = face_call(faces.crop_path, name)
        if not p.exists():
            raise HTTPException(404)
        return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    # ---- phone recordings over USB (Echo Collector) ----
    phone = phone_sync.AdbPhone()

    @app.get("/api/phone/status")
    def phone_status(subject: str = ""):
        root = root_for(subject)
        return phone_sync.status(root) if root.is_dir() else {"sessions": 0, "error": "Samsung SSD not connected"}

    @app.post("/api/phone/sync")
    async def phone_copy(subject: str = ""):
        try:
            r = await asyncio.to_thread(phone_sync.sync, phone, root_for(subject))
        except phone_sync.SyncError as e:
            raise HTTPException(400, str(e))
        log.info("phone sync copied=%d failed=%d", len(r["copied"]), len(r["failed"]))
        start_processing(subject)   # new sessions go into the pipelines right away, in the background
        return r

    job = {"running": False, "current": None, "done": [], "error": None}

    def suggest_memories(told: dict) -> None:
        """A "Tell me a memory" recording was transcribed → suggestions for the My memories page (local model only)."""
        try:
            n = mem_candidates.suggest(store, told["transcript"], told.get("question") or "", told["source"],
                                       cfg.llm.host, cfg.llm.model, told.get("period"))
            log.info("memory suggestions from a recording: %d", n)   # the memories themselves are not logged
        except Exception as e:
            log.warning("memory suggestions failed: %s", type(e).__name__)

    def start_processing(subject: str = ""):
        if job["running"]:
            return
        root = root_for(subject)
        original = subject_of(subject) is None       # ONBOARDING RULE: another person's recordings never touch the original's memories, personality or face

        def run():
            job.update(running=True, error=None, done=[])
            try:
                for rep in ingest.process_all(root, stt, lambda m: job.update(current=m), on_memory=suggest_memories if original else None):
                    job["done"].append(rep)
                if job["done"] and original:
                    update_personality()   # new own-words answers → new traits to review (decisions are kept)
                if original:
                    face_expressions.make_missing_previews(root)   # new expression recordings → preview in Avatar Collector
            except Exception as e:
                job["error"] = type(e).__name__
                log.warning("phone processing failed: %s", type(e).__name__)
            job.update(running=False, current=None)

        threading.Thread(target=run, daemon=True, name="phone-processing").start()

    @app.post("/api/phone/process")
    def phone_process(subject: str = ""):
        start_processing(subject)
        return phone_progress(subject)

    @app.get("/api/phone/process")
    def phone_progress(subject: str = ""):
        root = root_for(subject)
        return {**job, "pending": ingest.pending(root) if root.is_dir() else []}

    # ---- personality ("How I talk") ----
    pdir = cfg.resolve(cfg.personality_dir)

    def draft() -> dict:
        p = pdir / "draft.json"
        if not p.exists():
            raise HTTPException(404, "No personality draft yet.")
        return json.loads(p.read_text())

    prompt_file = cfg.resolve(cfg.personality_file)
    versions = Versions(pdir, prompt_file if prompt_file.exists() else ROOT / "config" / "personality.example.yaml")

    def save_draft(d: dict) -> None:
        versions.snapshot_if_stale()   # a copy of how it was before this editing session (undo)
        (pdir / "draft.json").write_text(json.dumps(d, indent=2))
        # what Echo uses: only approved traits, plus style numbers and the owner's own sentences as examples
        approved = [{"category": t["category"], "trait": t["trait"]} for t in d["traits"] if t["status"] == "approved"]
        prof = {"updated": time.strftime("%Y-%m-%dT%H:%M:%S"), "traits": approved, "style": d["style"],
                "quotes": [q["text"] for q in d["quotes"]]}
        if d.get("use_condensed") and d.get("condensed"):   # the short summary of the approved traits is what's used
            prof["condensed"] = [c["text"] for c in d["condensed"]]
        (pdir / "profile.json").write_text(json.dumps(prof, indent=2))

    @app.get("/api/personality")
    def personality():
        d = draft()
        return {k: d.get(k) for k in ("built_at", "examples", "dropped_ungrounded", "style", "traits", "facts",
                                      "condensed", "use_condensed")}

    pjob = {"running": False, "last": None, "error": None}

    def update_personality():
        """Analyze any new own-words recordings (keeps every decision the owner made). Runs in the background."""
        if pjob["running"] or not (pdir / "draft.json").exists():
            return
        def run():
            pjob.update(running=True, error=None)
            try:
                d = persona.build(cfg.resolve(cfg.dataset_root), pdir, cfg.llm.host, cfg.llm.model, helper=helper)
                save_draft(d)   # refresh profile.json (approved traits only)
                pjob["last"] = d["last_update"] | {"at": time.strftime("%Y-%m-%dT%H:%M:%S")}
                log.info("personality update: %s", pjob["last"])
            except Exception as e:
                pjob["error"] = type(e).__name__
                log.warning("personality update failed: %s", type(e).__name__)
            pjob["running"] = False
        threading.Thread(target=run, daemon=True, name="personality-update").start()

    @app.post("/api/personality/update")
    def personality_update():
        update_personality()
        return pjob

    @app.get("/api/personality/update")
    def personality_update_status():
        return pjob

    @app.post("/api/personality/condense")
    async def personality_condense():
        d = draft()
        d["condensed"] = await asyncio.to_thread(persona.condense, d, cfg.llm.host, cfg.llm.model, helper)
        d["use_condensed"] = bool(d["condensed"])
        save_draft(d)
        return {"condensed": d["condensed"], "use_condensed": d["use_condensed"]}

    @app.patch("/api/personality/condensed")
    def personality_condensed(body: CondensedIn):
        d = draft()
        if body.lines is not None:
            d["condensed"] = [{"text": t.strip()[:300], "from": (d.get("condensed") or [{}] * len(body.lines))[i].get("from", [])
                               if i < len(d.get("condensed") or []) else [], "edited_by_owner": True}
                              for i, t in enumerate(body.lines) if t.strip()]
        if body.use is not None:
            d["use_condensed"] = body.use and bool(d.get("condensed"))
        save_draft(d)
        return {"condensed": d.get("condensed"), "use_condensed": d.get("use_condensed")}

    @app.patch("/api/personality/trait/{tid}")
    def personality_trait(tid: str, body: TraitIn):
        d = draft()
        t = next((t for t in d["traits"] if t["id"] == tid), None)
        if not t or (body.status and body.status not in ("pending", "approved", "rejected")):
            raise HTTPException(400, "bad trait or status")
        if body.trait is not None and body.trait.strip():
            t.setdefault("trait_original", t["trait"])   # so later rebuilds still recognise it
            t["trait"] = body.trait.strip()[:300]
            t["edited_by_owner"] = True
        if body.status:
            t["status"] = body.status
        save_draft(d)
        return t

    @app.patch("/api/personality/fact/{fid}")
    def personality_fact(fid: str, body: FactIn):
        d = draft()
        f = next((f for f in d["facts"] if f["id"] == fid), None)
        if not f or body.status not in ("saved", "rejected"):
            raise HTTPException(400, "bad fact or status")
        if body.status == "saved" and f["status"] != "saved":   # the owner confirmed it: a real memory now
            m, dup = store.add(Memory(content=f["fact"], kind="fact", status="confirmed", source="owner:personality-review"))
            check_conflicts_later(m, dup)
            f["memory_id"] = m.id
        f["status"] = body.status
        save_draft(d)
        return f

    @app.post("/api/personality/try")
    async def personality_try(body: TryIn):
        q = body.question.strip()[:500]
        msgs = build_messages(q)
        msgs = [msgs[0]] + [m for m in msgs[1:-1] if m["role"] == "system"] + [msgs[-1]]   # no conversation history
        reply = await backend.chat(msgs)
        return {"question": q, "answer": reply.text}

    @app.post("/api/personality/rate")
    def personality_rate(body: RateIn):
        if body.rating not in ("like_me", "not_like_me"):
            raise HTTPException(400, "bad rating")
        pdir.mkdir(parents=True, exist_ok=True)
        with open(pdir / "evals.jsonl", "a") as f:
            f.write(json.dumps(body.model_dump() | {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                                     "traits_approved": len((persona.load_profile(pdir) or {}).get("traits", []))}) + "\n")
        return {"ok": True}

    # ---- personality versions (compare / undo) ----
    def conversation_turns() -> list[dict]:
        return [dict(r) for r in store.db.execute("SELECT role, content, ts FROM turns ORDER BY id")]

    @app.get("/api/longterm")
    def longterm_state():
        """CA 2.0 Phase 10: each measure's state (dormant with progress / baseline_set / ok / watch with reasons)."""
        last = lterm.last_run()
        return {"last_run": last, "baselines": lterm.baselines(), "settings": lterm.settings(),
                "next_run_due": lterm.due(), "data_leaves_this_computer": False}

    @app.post("/api/longterm/run")
    async def longterm_run_now():
        return await asyncio.to_thread(run_longterm)

    @app.post("/api/longterm/baseline/{metric}/reset")
    def longterm_reset(metric: str):
        """After an approved change meant to move a measure: start its baseline afresh (logged)."""
        done = lterm.reset_baseline(metric)
        log.info("long-term baseline reset: %s (%s)", metric, done)
        return {"reset": done}

    @app.get("/api/initiative")
    def initiative_state():
        """CA 2.0 Phase 9: what Echo would ask about next and why (scores are bookkeeping, not feelings)."""
        return initiative.report(store, curiosity, learning)

    @app.post("/api/lessons/insight")
    def add_insight(body: InsightIn):
        """Dream Bridge: an approved general insight becomes a lesson (never a memory). Max 3 active, 200 chars."""
        try:
            return trainer.add_insight(body.text, body.source, body.approved_by)
        except OverflowError as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.delete("/api/lessons/insight/{source}")
    def drop_insight(source: str):
        return {"dropped": trainer.drop_insight(source)}

    @app.post("/api/memory/dream_link")
    def add_dream_link(body: DreamLinkIn):
        """Dream Bridge: an approved dream connection between two EXISTING memories (never a new memory)."""
        from memory import dreamlinks
        try:
            return dreamlinks.add(store.db, body.a, body.b, body.source, by=f"{body.approved_by}:dream")
        except OverflowError as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.delete("/api/memory/dream_link/{a}/{b}")
    def remove_dream_link(a: int, b: int):
        from memory import dreamlinks
        return {"removed": dreamlinks.remove(store.db, a, b)}

    @app.get("/api/daydream/report")
    def daydream_report():
        if not dd_on:
            raise HTTPException(404)
        return daydream_score.report()

    # Phase 6: dream insights (memory/insights.py): candidate -> evaluated -> approved by a person; never a memory or fact
    @app.get("/api/insights")
    def insights_list(state: str | None = None):
        return {"insights": insights_mod.listing(store.db, state)}

    @app.post("/api/insights/sync")
    def insights_sync():
        """Pull the Dream Bridge's insight proposals in as candidates and run the automatic checks. Approves nothing."""
        insights_mod.snapshot(store.db, label="before sync")
        return insights_mod.sync_from_bridge(store.db, is_private=privacy.is_private)

    @app.post("/api/insights/{iid}/approve")
    def insights_approve(iid: int, body: InsightDecisionIn):
        """Approval needs the owner's PIN, so it only happens from the Echo Evolve screen (evolve/decide.py kind 'insight'). This route refuses on purpose:
        a local program that can reach this port must not be able to approve a dream's idea."""
        raise HTTPException(403, "Approve dream insights from the Echo Evolve screen (Memory Layers); it asks for your PIN.")

    @app.post("/api/insights/{iid}/retire")
    def insights_retire(iid: int, body: InsightDecisionIn):
        return {"retired": insights_mod.retire(store.db, iid, body.approved_by)}

    @app.get("/api/memory/dream_links")
    def dream_links():
        from memory import dreamlinks
        return {"links": dreamlinks.listing(store.db)}

    @app.get("/api/development")
    def development_report():
        """CA 2.0 Phase 8: does each lesson the owner taught work? Before vs since, from Echo's real conversation (local,
        my test turns left out). Rates and counts only. Nothing is switched off automatically: the owner decides."""
        return development.report(trainer.lessons(), conversation_turns())

    @app.get("/api/personality/layers")
    def personality_layers():
        """CA 2.0 Phase 8 (directive Layer A / §9): Echo's personality as four separate layers plus its change history.
        1 foundation = the base instructions (changed only by a personality version the owner restores/saves);
        2 stable tendencies = traits the owner approved from his own words; 3 learned preferences = Train Echo lessons, each
        with its measured effect; 4 temporary state = the current conversation's state (cleared as conversations end)."""
        prof = json.loads((pdir / "profile.json").read_text()) if (pdir / "profile.json").exists() else {}
        measured = {x["id"]: x for x in development.report(trainer.lessons(), conversation_turns())["lessons"]}
        vers = versions.list()
        history = [{"at": v.get("time") or v.get("at"), "what": "personality version", "note": v.get("note"),
                    "id": v.get("id")} for v in vers]
        for les in trainer.lessons():
            history.append({"at": les.get("added"), "what": "lesson added", "id": les["id"], "by": les.get("taught_by")})
            if les.get("dropped"):
                history.append({"at": les["dropped"], "what": "lesson dropped", "id": les["id"]})
        return {"foundation": {"file": versions.prompt.name, "sha256": versions.current_hashes().get("personality.yaml"),
                               "latest_version": (vers[-1] if vers else {}).get("id")},
                "stable_tendencies": {"traits": prof.get("traits", []), "updated": prof.get("updated"),
                                      "approved_by": "the owner (How I talk page)"},
                "learned_preferences": [{"id": les["id"], "text": les["text"], "active": les.get("active", True),
                                         "verdict": measured.get(les["id"], {}).get("verdict")}
                                        for les in trainer.lessons()],
                "temporary_state": cstate.snapshot(),
                "history": sorted(history, key=lambda h: str(h["at"] or ""))}

    @app.get("/api/personality/versions")
    def list_versions():
        return {"versions": versions.list(), "current": versions.current_id()}

    @app.post("/api/personality/versions")
    def save_version(body: VersionIn):
        return versions.snapshot(body.note or "saved by the owner")

    @app.get("/api/personality/versions/{vid}/diff")
    def diff_version(vid: str, against: str = "current"):
        try:
            return versions.diff(vid, against)
        except KeyError:
            raise HTTPException(404)

    @app.post("/api/personality/versions/{vid}/restore")
    def restore_version(vid: str):
        try:
            r = versions.restore(vid)
        except KeyError:
            raise HTTPException(404)
        prompt["text"] = compose_prompt()
        log.info("personality version restored: %s", vid)
        return r

    # ---- personality checks ----
    edir = pdir / "evals"
    eval_job = {"running": False, "done": 0, "total": 0, "error": None}

    async def run_evals(note: str = "", repeat: int = 2):
        cases = pevals.load_cases(edir / "cases.json")
        eval_job.update(running=True, done=0, total=len(cases) * repeat, error=None)
        results = []
        try:
            for c in cases:
                for _ in range(repeat):
                    qvec = await asyncio.to_thread(embedder.query, c["question"]) if embedder else None
                    msgs = build_messages(c["question"], c.get("speaker"), qvec)
                    msgs = [msgs[0], msgs[-1]]   # no conversation history: each check starts fresh
                    parser = StreamParser(allow_name=True)
                    parser.ask(c["question"])
                    async for piece in backend.chat_stream(msgs):
                        parser.feed(piece)
                    text = parser.finish().text
                    why = pevals.check(text, c.get("checks", {}))
                    results.append({"id": c["id"], "category": c["category"], "approved": c.get("approved", False),
                                    "reply": text, "passed": not why, "why": why})
                    eval_job["done"] += 1
            pevals.save_run(edir / "runs", results, versions.current_id() or versions.snapshot("automatic, checks run")["id"], note)
        except Exception as e:
            eval_job["error"] = type(e).__name__
            log.warning("personality checks failed: %s", type(e).__name__)
        eval_job["running"] = False

    @app.get("/api/personality/evals")
    def get_evals():
        rs = pevals.runs(edir / "runs")
        return {"cases": pevals.load_cases(edir / "cases.json"), "job": eval_job,
                "last": rs[-1] if rs else None, "history": [{"at": r["at"], "version": r["version"], "note": r["note"],
                                                            "summary": r["summary"]} for r in rs]}

    @app.post("/api/personality/evals/run")
    async def start_evals(body: VersionIn):
        if not eval_job["running"]:
            asyncio.create_task(run_evals(body.note or ""))
        return eval_job

    @app.patch("/api/personality/evals/{cid}")
    def patch_eval(cid: str, body: EvalCaseIn):
        cases = pevals.load_cases(edir / "cases.json")
        c = next((c for c in cases if c["id"] == cid), None)
        if not c:
            raise HTTPException(404)
        if body.remove:
            cases.remove(c)
        if body.approved is not None:
            c["approved"] = body.approved
        (edir / "cases.json").write_text(json.dumps(cases, indent=2))
        return {"ok": True}

    # ---- status page for whoever looks after Echo ----
    status_cache = {"at": 0.0, "report": None}

    @app.get("/api/status")
    async def status_report():
        if time.time() - status_cache["at"] > 5:   # a few system commands: don't run them more than every 5 s
            from core import status as st
            status_cache["report"] = await asyncio.to_thread(st.report, store, stt, ROOT, cfg.resolve(cfg.dataset_root), pdir)
            status_cache["report"]["claude"] = helper.status()
            status_cache["at"] = time.time()
        return status_cache["report"]

    @app.get("/api/claude")
    def claude_status():
        return helper.status()

    @app.post("/api/claude/test")
    async def claude_test():
        return await asyncio.to_thread(helper.test)

    @app.patch("/api/claude")
    def claude_settings(body: ClaudeIn):
        c = helper.config()
        if body.enabled is not None:
            c["enabled"] = body.enabled
        for job, on in (body.jobs or {}).items():
            if job in c["jobs"]:
                c["jobs"][job] = bool(on)
        helper.save_config(c)
        status_cache["at"] = 0.0
        return helper.status()

    @app.get("/api/hub")
    def hub_status():
        return hub.status()

    @app.post("/api/hub/ask")
    async def hub_ask(body: HubAskIn):
        """Coding / heavy-text job for the tower via the EchoLink Hub. answer is null if no machine could do it (do it locally)."""
        return {"answer": await asyncio.to_thread(hub.ask, body.prompt[:20000], body.mode)}

    @app.delete("/api/turns")
    def clear_conversation():
        """Clears Echo's view only; the conversation stays in the archive (the owner, 2026-10-31)."""
        return {"cleared": True, "archived_turns": store.clear_turns()}

    # ---- conversation ----
    # The parts of Echo's instructions that change as he talks (the people-and-memories pack, the latest conversation notes, words carried over a break) are
    # FROZEN between re-reads. Found 2026-11-12: background jobs changed them after almost every turn, so the start of the prompt differed from one question
    # to the next and each answer waited 30-40 s for the model to read its 8,000-token prompt again (the third question, with nothing changed, took 6 s).
    # They are refreshed only when the prompt is deliberately re-read (reread() below: startup, after notes are saved, after a break), which also warms it.
    PROMPT_BUDGET_TOKENS, CHARS_PER_TOKEN = 11500, 3.8      # of Echo's 16,384-token window (was 8,704 with a 4,500 budget until 2026-11-19: his instructions alone are ~6,100 tokens, so every turn was cut back to the last 2 exchanges and he lost the thread); the rest is for the answer. Estimate, not a count
    # 7000 -> 4500 (2026-11-16, the owner: answers on the tablet took 15-39 s to start; the model reads ~200 tokens/s, so a 7,000-token prompt is a 30 s wait. A flush now re-reads ~3,500 real tokens, not ~5,400.)
    # 3.3 -> 3.8 (2026-11-14): measured over 83 flushes, real tokens were 0.77x the estimate (worst 0.96), so the flush fired on 83 of 157
    # turns and each one rebuilt the history start = full ~30 s re-read of the prompt (qwen3.5 is hybrid: no partial cache reuse).
    vol_frozen: dict = {"parts": None, "ids": set()}

    def build_messages(text: str, speaker: str | None = None, qvec: list[float] | None = None,
                       extra_hint: str = "", query: str | None = None, warm_only: bool = False, refresh: bool = False) -> list[dict]:
        """Stable part first (base personality, approved traits, memories while few), then the conversation, then the
        parts that change every message (the owner's example sentences, memory search). Ollama reuses its work on an
        unchanged beginning, which cuts the wait for the first word. warm_only: just the part every next message shares
        (instructions + conversation), for reading it in advance — no memory search, nothing counted as used."""
        profile = persona.load_profile(pdir)
        notes = [n for n in store.summaries() if not privacy.is_private(n.content)]   # the instructions are the same for everyone, so they never carry the loved one's work
        pack_text, pack_ids = pack.get(refresh=False)   # people + top memories; refreshed in quiet time (below)
        pack_text = privacy.clean_lines(pack_text)
        if pack_ids:     # a memory left out of the shared pack must stay findable for the loved one: it is not "already included"
            ids = list(pack_ids)
            hidden = {r[0] for r in store.db.execute(f"SELECT id, content FROM memories WHERE id IN ({','.join('?' * len(ids))})", ids) if privacy.is_private(r[1])}
            pack_ids = {i for i in pack_ids if i not in hidden}
        recent_turns = privacy.clean_window(store.turns_window(as_sent=True, person=speaker, separate=person_window_on), speaker)   # first: after a break this is where the window resets
        carry, _ = focus.carryover(store)   # CA 2.0 Phase 3: their own words from before a break, until a note covers them
        if refresh or vol_frozen["parts"] is None:
            vol_frozen["parts"] = [pack_text, format_summaries(notes[-3:]), carry]       # the latest conversation notes
            vol_frozen["ids"] = {m.id for m in notes[-3:]} | pack_ids
        stable = [prompt["text"], persona.traits_block(profile), *vol_frozen["parts"]]
        system = "\n\n".join(x for x in stable if x)
        if not warm_only:   # diagnostics only (2026-11-25): which part of the system block changed (personality+lessons / traits / pack / notes / carry-over); hashes, never the text
            try:
                import hashlib
                parts_fp["v"] = "/".join(hashlib.sha1(str(x).encode()).hexdigest()[:4] for x in stable)
            except Exception:  # noqa: BLE001
                pass
        # Older notes or facts that match this message go with the message itself, not the system block: Ollama merges
        # every system message into the first one, so anything that changes there makes it re-read the whole
        # conversation (≈ 3 s). The stored conversation keeps only what was really said.
        if warm_only:
            window = [t if t["role"] != "user" else {**t, "content": strip_hints(t["content"])} for t in recent_turns]
            return [{"role": "system", "content": system}] + _scrub_window(window) + [{"role": "user", "content": text}]
        recent_ids = set(vol_frozen["ids"])       # what the (frozen) instructions already carry is not added again to the message
        # memory/retrieve.py: by meaning, words, who/what is named ("my" = the speaker), and when ("on Thursday");
        # at most 3, only ones the message really points to, plus short facts about the people named
        user = text
        conv_first = bool(conv_bound_on and query != "" and conversation_bound(
            text, [t["content"] for t in recent_turns if t["role"] == "user"],
            last_reply=next((t["content"] for t in reversed(recent_turns) if t["role"] == "assistant"), "")))   # Phase 1: about this conversation: older notes would only compete
        if query == "" or conv_first:   # small talk ("No problem."): no memory search (core/executive.py small_talk, 2026-11-05)
            log.info("recall skipped: %s", "this conversation answers it" if conv_first else "small talk")
            recall_info.update(ids=[], ms=0.0, res=None)
        else:
            res = recall.retrieve(query or text, qvec, speaker, k=3, exclude=recent_ids)   # query: topic-aware (focus.py)
            if speaker != "loved_one":     # the loved one's school work is hers alone (core/privacy.py)
                res.hits = [h for h in res.hits if not privacy.is_private(h.memory.content)]
                res.facts = {k: [f for f in v if not privacy.is_private(f)] for k, v in (res.facts or {}).items()}
            log.info("recall %d memories, facts about %d, %.1f ms: %s", len(res.hits), len(res.facts), res.ms,
                     "; ".join("+".join(r.split()[0] for r in h.why) for h in res.hits))   # reasons only, no content
            store.note_use([h.memory.id for h in res.hits])
            recall_info.update(ids=[h.memory.id for h in res.hits], ms=round(res.ms, 1), res=res, insight=None)
            ins = getattr(res, "insight", None)   # Phase 6: only if a memory it is built from survived the privacy filter above and this is not the loved one's session
            if ins and speaker != "loved_one" and set(ins.get("refs", [])) & {h.memory.id for h in res.hits}:
                recall_info["insight"] = ins
            if notes_diet:   # Evolution 1a': nothing that is still in view, and one memory (not three) for a statement
                seen = "\n".join([t["content"] for t in recent_turns if t["role"] == "user"][-NOTES_SEEN_TURNS:])
                asks = bool(development.QUESTION.search(text))
                note = format_for_message(res, store, seen=seen, max_hits=None if asks else 1)
            else:
                note = format_for_message(res, store)
            if recall_info.get("insight"):   # labelled so it can never be taken for something the owner said (memory/insights.py)
                seen_ins = "\n".join(t["content"] for t in recent_turns if t["role"] == "user")
                if recall_info["insight"]["text"].rstrip(".") in seen_ins:
                    recall_info["insight"] = None   # still in view from an earlier turn: not repeated (same rule as the other notes)
                else:
                    note = (note + "\n" if note else "") + insights_mod.note(recall_info["insight"])
            if note:
                user = note + "\n\n" + text
        if extra_hint:
            user = user + "\n\n" + extra_hint
        if role_hint and speaker in ("owner", "loved_one") and not warm_only:   # 2026-11-19: the small model answered "I'm just sitting here at work" as if it were Echo's own day
            user = user + "\n\n" + ROLE_NOTE.format(who=speaker.title())
        if speaker:   # like the notes, this goes with the message only; the stored conversation keeps what was said
            user = (f"[Recognised by voice: {speaker.title()} is speaking]" if speaker != "unknown"
                    else "[Voice not recognised for sure: I don't call them the loved one or the owner until I know who it is]") + "\n" + user
        def _window(turns):
            return _scrub_window([t if t["role"] != "user" else {**t, "content": strip_hints(t["content"])} for t in turns])
        window = _window(recent_turns)
        # Flush (the owner, 2026-11-13): several plugins can be active and Echo's window is small (about PROMPT_BUDGET_TOKENS may be spent on the prompt, the rest is
        # for the answer). If it would not fit, the conversation window starts again from the last few turns (older ones are in the notes); it stays that way, so the
        # start of the prompt stays steady again after this one re-read.
        est = (len(system) + len(user) + sum(len(t["content"]) for t in window)) / CHARS_PER_TOKEN
        if est > PROMPT_BUDGET_TOKENS and len(window) > 4 and not warm_only:
            before = len(window)
            window = _window(privacy.clean_window(store.turns_window(as_sent=True), speaker)) if store.shrink_window(4) else window
            log.info("prompt flush: about %d tokens was over the %d budget; conversation window %d -> %d turns", est, PROMPT_BUDGET_TOKENS, before, len(window))
        msgs = [{"role": "system", "content": system}] + window + [{"role": "user", "content": user}]
        if not warm_only:     # 2026-11-16: where does this prompt first differ from the last one? (the model only reads what comes after that point; hints added later reach msgs[-1] in place)
            try:
                old, kept = prompt_prev.get("msgs"), None
                if old:
                    kept = next((i for i, (x, y) in enumerate(zip(old, msgs)) if x["content"] != y["content"]), min(len(old), len(msgs)))
                    where = "none" if kept >= len(old) else f"msg {kept} ({msgs[kept]['role']})"
                    if kept < len(old) and kept < len(msgs):
                        x, y = old[kept]["content"], msgs[kept]["content"]
                        off = next((j for j, (c, d) in enumerate(zip(x, y)) if c != d), min(len(x), len(y)))
                        where += f" at char {off}"
                    before = sum(len(m["content"]) for m in msgs[:kept]) + (off if kept < len(old) and kept < len(msgs) else 0)
                    log.info("prompt prefix: first change %s; ~%d of ~%d tokens unchanged before it (system %d, window %d turns, last msg %d tokens)", where,
                             before / CHARS_PER_TOKEN, sum(len(m["content"]) for m in msgs) / CHARS_PER_TOKEN, len(system) / CHARS_PER_TOKEN, len(window), len(user) / CHARS_PER_TOKEN)
                prompt_prev["msgs"] = msgs
            except Exception:  # noqa: BLE001
                pass
        return msgs

    prompt_prev: dict = {"msgs": None}
    parts_fp: dict = {"v": ""}                 # diagnostics only (2026-11-25), see build_messages
    _sys_note: dict = {"at": 0.0, "v": ""}

    def _mem_note() -> str:
        """Diagnostics only (2026-11-25): swap in use and the macOS free-memory level, read at most every 30 s, so a slow turn can be matched with memory pressure."""
        if time.time() - _sys_note["at"] > 30:
            try:
                sw = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, timeout=1).stdout
                lvl = subprocess.run(["sysctl", "-n", "kern.memorystatus_level"], capture_output=True, text=True, timeout=1).stdout.strip()
                used = re.search(r"used = ([\d.]+)M", sw)
                _sys_note.update(at=time.time(), v=f"swap_used_mb={used[1] if used else '?'} mem_free_pct={lvl or '?'}")
            except Exception:  # noqa: BLE001
                _sys_note.update(at=time.time(), v="")
        return _sys_note["v"]

    def _scrub_window(window: list[dict]) -> list[dict]:
        waiting = False   # old life questions always hidden: the model kept re-asking them (a story hint names the one answered)
        last_a = max((i for i, t in enumerate(window) if t["role"] == "assistant"), default=-1)
        window = [t if t["role"] != "assistant" or (waiting and i == last_a) else {**t, "content": curiosity.scrub(t["content"])}
                  for i, t in enumerate(window)]
        checking = voice["check"] is not None   # my "Is that you?" waiting for an answer stays visible
        window = [t if t["role"] != "assistant" or (checking and i == last_a) else {**t, "content": scrub_identity(t["content"])}
                  for i, t in enumerate(window)]
        return window

    windows: list[WebSocket] = []  # open Echo windows; only the newest one may use the microphone
    phone_socks: dict[str, list[WebSocket]] = {}   # connected tablets by user: plugin alerts (new mail, a text, an event starting) reach them too

    async def training_hint(sock: WebSocket) -> None:
        try:
            await sock.send_json({"type": "training", "testing": trainer.testing, "busy": trainer.busy,
                                  "wrong": len(trainer.pending())})
        except Exception:
            pass

    async def daydream_hint(sock: WebSocket, state: str) -> None:
        """The small line in Echo's window: is Daydream on, and how to start or stop it (only where it exists)."""
        if not dd_on:
            return
        try:
            await sock.send_json({"type": "daydream", "state": state})
        except Exception:
            pass

    async def show_step(sock: WebSocket, step: "training.Step") -> None:
        """Training conversation (core/trainer.py): say it, offer buttons, replay the owner's words, or wait for Claude."""
        while step:
            if step.say:
                store.add_turn("assistant", step.say)
                await sock.send_json({"type": "reply", "text": step.say, "expression": step.expression,
                                      "intensity": 0.3 if step.expression != "neutral" else 0.0, "training": True})
            if step.choices:
                await sock.send_json({"type": "choices", "options": step.choices})
            if step.replay:
                await sock.send_json({"type": "replay", **step.replay})
            await training_hint(sock)
            if not step.work:
                await sock.send_json({"type": "state", "state": "idle"})
                return
            await sock.send_json({"type": "state", "state": "thinking"})
            try:
                step = await asyncio.to_thread(step.work)
            except Exception as e:  # noqa: BLE001
                log.warning("training step failed: %s", type(e).__name__)
                trainer.state = {"mode": "idle"}
                step = training.Step("Something went wrong in training, so I've paused it. Say \"Train Echo\" to go on.",
                                     expression="neutral")

    # core/music.py: "listen to this <YouTube link>" → approved genres/artists only (config/music.json), one at a time
    music_list = ROOT / "config" / "music.json"
    music_lock = asyncio.Lock()
    # 2026-11-03: listening WITH the owner/the loved one through the room mic (core/hearing.py; audio in memory only)
    def lyric_lookup(phrase: str) -> list[str]:
        """Part 2 (the owner: "lyric words only"): a few sung words → DuckDuckGo → result titles. Audited."""
        from core import search
        t0 = time.perf_counter()
        try:
            hits = search.search(f"{phrase} lyrics", limit=6)
            outcome = "ok"
        except Exception as e:  # noqa: BLE001
            hits, outcome = [], type(e).__name__
        tool_audit("lyric_lookup", "duckduckgo.com", "listening with me", outcome, len(phrase),
                   round((time.perf_counter() - t0) * 1000))
        return [h.title for h in hits]

    hear = hearing.Hearing(Path(store.path).parent / "hearing",
                           speaker_scores=lambda a: speakers.scores(a) if speakers.available else {},
                           stt_sync=getattr(stt, "transcribe_sync", None), may_split=lambda: SCHED.quiet(),
                           lookup=lyric_lookup, voice_embed=lambda a: speakers.embed(a) if speakers.available else None)
    hear_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="hearing")

    def song_print_saved(info, y) -> None:
        title, artist = hearing.title_artist(info)
        hear.library.add(title, artist, hearing.song_print(y), vid=info.id)

    async def tell_windows(text: str, expression: str = "neutral", why: str = "something I said on my own") -> None:
        """Something Echo says on his own (e.g. after listening): shown, spoken and kept in the conversation.
        In testing mode it gets 👍/👎 too (logged as said on his own: it can't be replayed)."""
        store.add_turn("assistant", text)
        fid = trainer.record(f"({why})", text, training.SELF)
        for w in windows[-1:]:
            try:
                await w.send_json({"type": "reply", "text": text, "expression": expression,
                                   "intensity": 0.3 if expression != "neutral" else 0.0, **({"fid": fid} if fid else {})})
                await w.send_json({"type": "state", "state": "idle"})
            except Exception:
                pass

    quiet = {"until": 0.0}         # no "tell me about your life" questions until then (after commands, during songs)
    along: dict = {"task": None, "closed": None, "vid": None, "title": ""}   # the song I'm listening along to (newest only)

    def hush(seconds: float = 300) -> None:
        quiet["until"] = max(quiet["until"], time.time() + seconds)

    async def run_listen(vid: str, by: str, along_mode: bool = False) -> "music.Result":
        loop = asyncio.get_running_loop()

        def stt_call(seg):
            return asyncio.run_coroutine_threadsafe(stt.transcribe(seg), loop).result(timeout=120)
        async with music_lock:
            try:
                res = await asyncio.to_thread(
                    music.listen, vid, list_path=music_list, tmp_root=ROOT / "data" / "tmp" / "music", learner=learner,
                    classify=music.ollama_classifier(cfg.llm.host, cfg.llm.model), stt_call=stt_call, by=by,
                    along=along_mode, on_audio=song_print_saved, needs_print=lambda v: hear.library.by_vid(v) is None)
            except Exception as e:  # noqa: BLE001
                log.warning("listen job crashed: %s", type(e).__name__)
                res = music.Result(False, "Something went wrong while I was listening, sorry.")
        tool_audit("listen_music", "youtube.com", "along" if along_mode else "asked", res.kind, 0,
                   max(res.timings.values()) if res.timings else 0)
        return res

    async def listen_job(vid: str, by: str) -> None:
        res = await run_listen(vid, by)
        await tell_windows(res.say, "smiling" if res.ok else "neutral", "I said this after listening to a song you sent")

    async def follow_tabs(vid: str, by: str, started: float, closed: asyncio.Event, tabs: list,
                          first: asyncio.Task) -> "music.Result | None":
        """2026-11-03: follow the song in Chrome itself. YouTube plays the next song on its own (and its opener policy
        makes my page think the music window closed at once), so every few seconds I look at the YouTube tabs: a new
        video there → I listen along to that one too; no YouTube tab any more → the music is over. Returns the
        result for the last song that played."""
        jobs: dict[str, asyncio.Task] = {vid: first}
        current, gone, seen = vid, 0, False
        # older songs' listening jobs finish in the background (one at a time, music_lock)
        while time.time() - started < FOLLOW_MAX:
            vids = [v for v in (music.video_id(u) for u, _t in tabs) if v]
            seen = seen or bool(vids)
            if not seen and time.time() - started > FOLLOW_GRACE:
                return None   # my window isn't among the tabs I can see (Echo's own Chrome): use the song's length
            if vids:
                gone = 0
                if current not in vids and time.time() - started > FOLLOW_GRACE:   # YouTube went on to another song
                    # (autoplay, or the owner clicked one); not in the first seconds, while my window is still opening
                    current = vids[0]
                    title = next((browser.tab_song(t) for u, t in tabs if music.video_id(u) == current), "")
                    along.update(vid=current, title=title)
                    log.info("music moved on: now id=%s", current)
                    if current not in jobs:
                        jobs[current] = asyncio.create_task(run_listen(current, by, along_mode=True))
            elif time.time() - started > FOLLOW_GRACE:
                gone += 1
                if gone >= 2:   # twice in a row, so a page reload doesn't end it
                    break
            hush(600)
            try:   # my page's "closed" signal only makes me look sooner; Chrome decides
                await asyncio.wait_for(closed.wait(), timeout=FOLLOW_EVERY)
                closed.clear()
            except asyncio.TimeoutError:
                pass
            got = await asyncio.to_thread(browser.youtube_tabs)
            if got is None:   # can't ask Chrome any more: treat it as stopped
                break
            tabs = got
        return await jobs[current]

    async def listen_along(vid: str, by: str, started: float, closed: asyncio.Event) -> None:
        """the owner/the loved one asked me to play a song: I listen to it too, stay quiet while it plays, then talk about it.
        When it ends I close the music window (the mic comes back); if they close it first, I talk right away.
        If I can see Chrome's tabs, I follow what's really playing there instead of the song's length."""
        try:
            along.update(vid=vid, title="", started=started)
            await asyncio.sleep(min(1.0, FOLLOW_EVERY))   # let the music window open first
            tabs = await asyncio.to_thread(browser.youtube_tabs)
            first = asyncio.create_task(run_listen(vid, by, along_mode=True))
            first.add_done_callback(lambda t: along.update(title=t.result().info.title)
                                    if not t.cancelled() and t.result().info and along.get("vid") == vid else None)
            res = await follow_tabs(vid, by, started, closed, tabs, first) if tabs is not None else None
            if res is not None:
                along.update(vid=None, title="")
                for w in windows[-1:]:
                    try:
                        await w.send_json({"type": "music_stop"})
                    except Exception:
                        pass
                await asyncio.sleep(1.5)
                await tell_windows(music.after_song(res), "smiling", "I said this when the music I listened along to ended")
                return
            res = await first
            if not closed.is_set() and res.info and res.info.duration:
                left = res.info.duration - (time.time() - started) + 4
                hush(left + 300)
                log.info("listening along id=%s kind=%s, speaking in %.0f s", vid, res.kind, left)
                try:
                    await asyncio.wait_for(closed.wait(), timeout=max(0.0, min(left, music.MAX_SECONDS)))
                except asyncio.TimeoutError:
                    pass
            for w in windows[-1:]:
                try:
                    await w.send_json({"type": "music_stop"})   # song over: close it, mic back on
                except Exception:
                    pass
            along.update(vid=None, title="")
            await asyncio.sleep(1.5)   # let the mic settle before I speak
            await tell_windows(music.after_song(res), "smiling", "I said this when a song I listened along to ended")
        except asyncio.CancelledError:   # another song was asked for: that one takes over
            pass

    duck_state = {"warned": False}

    async def duck(on: bool) -> None:
        got = await asyncio.to_thread(browser.duck_music, on)
        if got == "js_off" and not duck_state["warned"]:   # once per run: tell the owner how to switch it on
            duck_state["warned"] = True
            log.info("music duck: Chrome's 'Allow JavaScript from Apple Events' is off")
            for w in windows[-1:]:
                try:
                    await w.send_json({"type": "note", "text": "To make the music softer while I talk, Chrome needs one "
                                       "setting: View > Developer > Allow JavaScript from Apple Events."})
                except Exception:
                    pass
        elif got not in ("ok", "none"):
            log.info("music duck: %s", got)

    async def now_playing() -> str:
        """2026-11-03 "What is playing right now?": read it from Chrome itself (YouTube may have moved on by itself)."""
        tabs = await asyncio.to_thread(browser.youtube_tabs)
        if tabs is None:
            return ("I can't see Chrome's tabs just now, so I can't tell what's playing. macOS may need to let me "
                    "control Google Chrome: System Settings, Privacy and Security, Automation.")
        if along.get("vid") and not any(music.video_id(u) == along["vid"] for u, _t in tabs):
            known = along.get("title") or ""
            return ((f"The last song I put on was {music.Info(id='', url='', title=known).label()}" if known else
                     "I put a song on in my music window") +
                    ", but I can't see that window, so if YouTube has moved on to another song I can't tell which.")
        if not tabs:
            return "Nothing is playing on YouTube in Chrome right now."
        mine = along.get("vid")
        url, title = next(((u, t) for u, t in tabs if mine and music.video_id(u) == mine), tabs[0])
        song = browser.tab_song(title)
        if not song:
            return "There's a YouTube video open in Chrome, but I can't read its name yet."
        label = music.Info(id=music.video_id(url) or "", url=url, title=song).label()
        more = f" There are {len(tabs)} YouTube videos open; that's the one in front." if len(tabs) > 1 and not mine else ""
        return f"It's {label}.{more}"

    async def watch_video(vid: str, started: float, closed: asyncio.Event) -> None:
        """A video (not music): no listening along; when it ends I close its window so the mic comes back on."""
        try:
            info = await asyncio.to_thread(music.fetch_info, vid)
            left = min(max(0.0, info.duration - (time.time() - started) + 3), music.MAX_SECONDS) if info.duration else 0
            hush(left + 300)
            if left:
                try:
                    await asyncio.wait_for(closed.wait(), timeout=left)
                except asyncio.TimeoutError:
                    pass
            if not closed.is_set():
                for w in windows[-1:]:
                    await w.send_json({"type": "music_stop"})
        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa: BLE001  (no length known: the window stays until it is closed)
            log.info("video length unknown: %s", type(e).__name__)

    async def start_music(sock: WebSocket, url: str, vid: str, by: str, along_on: bool = True) -> None:
        """Play in Echo's own music window (the page mutes the mic); music is listened along to, videos just play."""
        if along["task"] and not along["task"].done():
            along["task"].cancel()
        along["closed"] = asyncio.Event()
        along["started"] = time.time()
        await sock.send_json({"type": "music", "url": url, "vid": vid})
        along["task"] = asyncio.create_task(listen_along(vid, by, time.time(), along["closed"]) if along_on
                                            else watch_video(vid, time.time(), along["closed"]))

    @app.post("/api/hearing/chunk")
    async def hearing_chunk(request: Request):
        """A few seconds of raw room-mic audio (float32, 22,050 Hz) while listening with the owner/the loved one. This Mac only;
        turned into numbers in memory, never written to disk."""
        if not request.client or request.client.host not in ("127.0.0.1", "::1", "testclient"):   # (tests' client)
            raise HTTPException(403, "local only")
        if not hear.active():
            return {"active": False}
        body = await request.body()
        if len(body) % 4 or len(body) > 4 * hearing.SR * 20:
            raise HTTPException(400, "bad audio")
        y = np.frombuffer(body, dtype="<f4").copy()
        got = await asyncio.get_running_loop().run_in_executor(hear_pool, hear.feed, y)
        if got.get("new") and got.get("song"):
            log.info("hearing: recognised (conf %.2f)", got.get("confidence", 0))
            for w in windows[-1:]:
                try:
                    await w.send_json({"type": "note", "text": f"🎧 I think this is {got['song']}."})
                except Exception:
                    pass
        if got.get("guess"):
            log.info("hearing: guessed a song from the words")
            for w in windows[-1:]:
                try:
                    await w.send_json({"type": "note", "text": f"🎧 From the words I made out, it might be {got['guess']}. "
                                       "Ask me what I hear."})
                except Exception:
                    pass
        if "room_off_db" in got:
            log.info("hearing: room tuned (%d), was off by %.2f dB", hear.room.count, got["room_off_db"])
        return {k: v for k, v in got.items() if k in ("active", "skipped", "why", "song", "confidence", "new")}

    @app.post("/api/say")
    async def say_test(body: SayIn, request: Request):
        """Test only (scripts/say_test.py): the open window says this text as if the LLM wrote it, so stage-direction
        cues drive the face. Only from this Mac; not stored in the conversation."""
        if not request.client or request.client.host not in ("127.0.0.1", "::1"):
            raise HTTPException(403, "local only")
        if not windows:
            raise HTTPException(409, "Echo's window isn't open")
        sock, parser = windows[-1], StreamParser(allow_name=True)
        text = body.text.strip()[:2000]
        for i in range(0, len(text), 8):   # small pieces, like the model streams
            delta = parser.feed(text[i:i + 8])
            if delta:
                await sock.send_json({"type": "delta", "text": delta, "expression": parser.expression,
                                                  "blinks": parser.blinks})
            await asyncio.sleep(0.02)
        reply = parser.finish()
        if parser.leftover.strip():
            await sock.send_json({"type": "delta", "text": parser.leftover, "expression": parser.expression,
                                      "blinks": parser.blinks})
        await sock.send_json({"type": "reply", "text": reply.text, "expression": reply.expression,
                              "intensity": reply.intensity})
        await sock.send_json({"type": "state", "state": "idle"})
        return {"spoken": reply.text}

    async def group_reply(sock: WebSocket, text: str, grp: dict) -> None:
        """Echo talking WITH the owner and someone on a speakerphone call (they agreed on the device). His personality and
        memories are read as usual, but nothing is written: no turns, no memories, no questions of his own, no EDIM."""
        SCHED.turn_started()
        await sock.send_json({"type": "state", "state": "thinking"})
        try:
            msgs = build_messages(text, "owner", None)       # his memories may help; nothing is written
            msgs[-1]["content"] += "\n\n" + group_note(grp)
            parser = StreamParser(allow_name=True)
            async for piece in backend.chat_stream(msgs):
                if (delta := parser.feed(piece)):
                    await sock.send_json({"type": "delta", "text": delta, "expression": parser.expression,
                                          "blinks": parser.blinks})
            reply = parser.finish()
            await sock.send_json({"type": "reply", "text": reply.text, "expression": reply.expression,
                                  "intensity": reply.intensity, "group": True})
        except Exception as e:  # noqa: BLE001
            log.warning("group reply failed: %s", type(e).__name__)
            await sock.send_json({"type": "error", "text": "I couldn't answer just now."})
        await sock.send_json({"type": "state", "state": "idle"})

    # 11-17 review: the phone connection used to trust "?client=phone&user=owner" from anyone who could reach the port. Now only the Echo Link gateway,
    # which has checked the phone's key, can claim a person: it must send this random key (a 0600 file next to its data; the core makes it if missing).
    phone_key_file = Path(store.path).parent / "echolink" / "core.key"

    def _ensure_phone_key() -> str:
        try:
            k = phone_key_file.read_text().strip()
        except OSError:
            k = ""
        if len(k) < 32:
            phone_key_file.parent.mkdir(parents=True, exist_ok=True)
            k = secrets.token_urlsafe(32)
            fd = os.open(phone_key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, k.encode())
            finally:
                os.close(fd)
        return k

    phone_key = _ensure_phone_key()
    app.state.phone_key = phone_key

    def _origin_ok(origin: str | None) -> bool:
        """A web page on another site can open a WebSocket to 127.0.0.1 (no CORS for sockets): only Echo's own page (or no Origin at all: the
        Echo Link gateway, scripts and tests are not browsers) may connect. Found in the 11-17 review: any site could claim to be the owner's phone."""
        if not origin:
            return True
        h = urlsplit(origin)
        return h.scheme in ("http", "https") and h.hostname in ("127.0.0.1", "localhost", "::1", "testserver")

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        if not _origin_ok(sock.headers.get("origin")):
            log.warning("refused a socket from another site: %s", (sock.headers.get("origin") or "")[:60])
            await sock.close(code=1008)
            return
        if sock.query_params.get("client") == "phone" and not hmac.compare_digest((sock.headers.get("x-echolink-key") or "").encode(), phone_key.encode()):
            log.warning("refused a phone socket without the gateway key")
            await sock.close(code=1008)
            return
        await sock.accept()
        # A phone through Echo Link (echolink/, which checked the phone's key and fixed its person) never silences the
        # Mac window and gets no shared history (the owner's and the loved one's conversations stay apart). Windows: newest wins.
        phone_user = sock.query_params.get("user") if sock.query_params.get("client") == "phone" else None
        if phone_user not in (None, "owner", "loved_one"):
            await sock.close(code=1008)
            return
        if not phone_user:
            for old in list(windows):  # works across browsers/profiles, unlike the page's BroadcastChannel
                try:
                    await old.send_json({"type": "stand_down"})
                except Exception:
                    pass
            windows.append(sock)
            if hear.active():   # a reloaded window picks the listening back up
                await sock.send_json({"type": "hear", "on": True})
        if phone_user:
            phone_socks.setdefault(phone_user, []).append(sock)
        await sock.send_json({"type": "history", "turns": [] if phone_user else store.recent_turns(MAX_TURNS),
                              "training": {"testing": trainer.testing, "busy": trainer.busy, "wrong": len(trainer.pending())}})
        if phone_user:   # the tablet's History bar: this person's past searches (never the other person's)
            try:
                await sock.send_json({"type": "search_history", "items": answer_book.history(phone_user)})
                if phone_user in chatdoc.USERS and (pd := chatdrafts.pending(phone_user)):   # a draft she never approved: shown again
                    await doc_push(phone_user, pd)
            except Exception as e:  # noqa: BLE001
                log.warning("search history not sent: %s", type(e).__name__)
        asked: dict[str, str] = (cstate.get("which_one") or {}).get("answers") or {}   # my last "which one?" (restored)
        dds = daydream.Session()
        await daydream_hint(sock, dds.state)

        async def plain_reply(say: str, expression: str = "neutral", fid: int | None = None) -> None:
            store.add_turn("assistant", say)
            await sock.send_json({"type": "reply", "text": say, "expression": expression,
                                  "intensity": 0.3 if expression != "neutral" else 0.0, **({"fid": fid} if fid else {})})
            SCHED.spoken_until(time.time() + speech_seconds(say))
            await sock.send_json({"type": "state", "state": "idle"})

        async def daydream_job(task: str, spk: str | None) -> None:
            """Runs beside the conversation, so "wake up" still gets through while Echo is thinking."""
            try:
                use_claude = dd_cfg["claude"]["use"]   # + jobs.daydream in config/claude.json, checked on each call
                drafters = {}
                if dd_cfg["tower"]["use"]:
                    drafters["tower"] = daydream.tower_drafter(dd_cfg)   # through the Dream Bridge (rev e)
                if use_claude:
                    drafters["claude"] = daydream.claude_drafter(helper)
                dds.result = daydream.Result(task=task)
                res = await asyncio.wait_for(daydream.run(
                    task, dd_local, dd_cfg, drafters, daydream.claude_critic(helper) if use_claude else None,
                    daydream.claude_checker(helper) if use_claude else None, on_event=dds.report, res=dds.result),
                    dd_cfg["task_timeout_s"])
                log.info("daydream done ok=%s parts=%d helpers=%s issues=%d ms=%s", res.ok, len(res.parts),
                         res.helpers, len(res.issues), res.ms.get("total"))
                if res.ok:   # the leading [smiling] tag and *face cues* become the face, never spoken (schema.py)
                    sp = StreamParser()
                    sp.feed(res.answer)
                    said = sp.finish()
                    fid = trainer.record(task, said.text, spk)
                    store.add_turn("assistant", said.text + "\n\n" + daydream.LEAVE)
                    await sock.send_json({"type": "reply", "text": said.text + "\n\n" + daydream.LEAVE,
                                          "expression": said.expression, "intensity": 0.3, "ddid": res.id,
                                          **({"fid": fid} if fid else {})})
                    SCHED.spoken_until(time.time() + speech_seconds(said.text))
                    await sock.send_json({"type": "state", "state": "idle"})
                    asyncio.create_task(dd_compare(res))
                else:
                    await plain_reply(daydream.FAILED)
            except asyncio.CancelledError:
                raise   # "wake up": already answered
            except Exception as e:  # noqa: BLE001  (timeout, model gone: never take the conversation down)
                log.warning("daydream failed: %s", type(e).__name__)
                try:
                    await plain_reply(daydream.FAILED)
                except Exception:  # noqa: BLE001
                    pass
            dds.state, dds.job = "idle", None
            await daydream_hint(sock, "idle")

        async def perform(act, spk) -> str:
            """Carry out an open/play Action (a command, or a "yes" to my offer); returns what to say."""
            say = act.say
            if act.close is not None:   # 2026-11-02: closing Chrome tabs showing that site
                n = await asyncio.to_thread(browser.run_close, act.close)
                log.info("browser close: %s tab(s)", n)
                if n is None:
                    return ("I couldn't close it. macOS may need to let me control Google Chrome: System Settings, "
                            "Privacy and Security, Automation.")
                return say if n else f"I don't see {act.say.removeprefix('Closing ').rstrip('.')} open in Chrome."
            hush()
            who_by = spk if spk and spk != "unknown" else "owner"
            top = await asyncio.to_thread(browser.youtube_top, act.play, act.random, act.exclude,
                                          act.avoid) if act.play else None
            if top and (vid := music.video_id(top)):   # play in my own window, mic off (music: listen along too)
                await start_music(sock, top, vid, who_by, along_on=not act.video)
                if not act.video:
                    last_play.update(artist=browser.last_artist(act.play, browser.music_artists()), vid=vid,
                                     at=time.time())
            elif (act.url is not None or act.script) and not await asyncio.to_thread(browser.run, act):
                say = "I couldn't open that just now. Is Google Chrome installed?"
            elif act.url:
                last_opened.update(host=browser._host(act.opened or act.url), name=act.say.removeprefix("Opening ").rstrip("."),
                                   at=time.time(), url=act.opened or act.url)
                cstate.set("opened", dict(last_opened))
            log.info("browser action url=%s script=%s play=%s", bool(act.url), bool(act.script), bool(act.play))
            return say

        def done(rec: cws.TurnRecord, route: str, spk: str | None) -> None:   # workspace record (observe only)
            rec.speaker = spk or "typed"
            if not rec.ecw:   # commands etc.: a minimal workspace snapshot
                rec.ecw = cws.LiveState(current_goal=rec.plan.get("kind"), next_action=route,
                                        active_context={"route": route}).snapshot()
            if not route.startswith("llm"):
                rec.first_word()   # commands answer at once
            if not rec.exec:   # Phase 7: commands, trainer, errors: the kind and the cache state still recorded
                rec.exec = {"kind": rec.plan.get("kind"), "cache": cache_state, "answered_by": route}
            rec.dialogue = edim.record()   # EDIM/awareness (ids and rule names only; {} when off)
            wslog.save(rec, route)
            try:   # CA 2.0: the persistent state after this turn (ids/labels only)
                ecw = rec.ecw if isinstance(rec.ecw, dict) else {}
                cstate.turn(spk, route, rec.plan.get("kind"), list(rec.memory_ids or []),
                            entity_names(ecw.get("related_concepts")))
            except Exception as e:  # noqa: BLE001
                log.warning("state save failed: %s", type(e).__name__)
        try:
            # Stop button (the owner, 2026-11-13): messages are read by their own task, so a "stop" can arrive while Echo is still working on the last one;
            # it cancels that work (the language model stops too), forgets the unanswered question, and Echo is ready again.
            inbox: asyncio.Queue = asyncio.Queue()
            busy = {"on": False}
            me = asyncio.current_task()

            async def reader():
                try:
                    while True:
                        m = await sock.receive_json()
                        if phone_user:
                            note_tablet(phone_user)      # a tablet is talking to me: the Mac's microphone rests
                        if isinstance(m, dict) and m.get("type") == "stop":
                            while not inbox.empty():
                                inbox.get_nowait()          # anything he typed behind it is cleared too
                            if busy["on"]:
                                busy["stopped"] = True
                                me.cancel()
                            continue
                        if isinstance(m, dict) and m.get("type") == "clear_search_history":     # the tablet's History bar: forget THIS person's past searches only
                            if phone_user:
                                try:
                                    n = await asyncio.to_thread(answer_book.forget_history, phone_user)
                                    log.info("search history cleared (%s): %d", phone_user, n)
                                    for ws in list(phone_socks.get(phone_user, [])):
                                        await ws.send_json({"type": "search_history", "items": []})
                                except Exception as e:  # noqa: BLE001
                                    log.warning("search history not cleared: %s", type(e).__name__)
                            continue
                        inbox.put_nowait(m)
                except BaseException as e:  # noqa: BLE001  (a window that closed: the main loop ends the same way as before)
                    inbox.put_nowait(e if isinstance(e, Exception) else WebSocketDisconnect())

            reader_task = asyncio.create_task(reader())
            while True:
                try:
                    busy["on"] = False
                    msg = await inbox.get()
                    if isinstance(msg, BaseException):
                        raise msg
                    busy["on"] = True
                    if msg.get("type") == "music_closed":   # the owner closed the music window: talk about it now
                        if time.time() - along.get("started", 0) < EARLY_CLOSE_S:
                            continue   # YouTube's opener policy makes my page see the window "closed" ~1 s after it opens
                        if along.get("closed"):
                            along["closed"].set()
                        continue
                    if msg.get("type") == "interrupted":   # Phase 5: they talked over me; what they HEARD is what counts (core/interrupt.py)
                        try:
                            row = store.db.execute("SELECT id, content FROM turns WHERE role='assistant' ORDER BY id DESC LIMIT 1").fetchone()
                            if row and interrupt_on:
                                heard = str(msg.get("heard", ""))[:6000]
                                new = interrupt_mod.stored_text(row["content"], heard)
                                if new != row["content"]:
                                    with store.db:
                                        store.db.execute("UPDATE turns SET content=? WHERE id=?", (new, row["id"]))
                                    interrupt_notes["next"] = interrupt_mod.note(row["content"], heard)
                        except Exception as e:  # noqa: BLE001
                            log.warning("interrupted handling failed: %s", type(e).__name__)
                        continue
                    if msg.get("type") == "duck":   # I'm talking over music: softer music while I speak (2026-11-03)
                        asyncio.create_task(duck(bool(msg.get("on"))))
                        continue
                    if msg.get("type") == "music_failed":   # the window couldn't open one: open it in Chrome instead
                        url = str(msg.get("url", ""))
                        if music.video_id(url):
                            await asyncio.to_thread(browser.run, browser.Action(say="", url=url))
                        continue
                    if msg.get("type") == "feedback":   # 👍/👎 on a reply (testing mode)
                        try:
                            fid = int(msg.get("fid"))
                        except (TypeError, ValueError):
                            continue
                        step = trainer.vote(fid, str(msg.get("vote", "")), str(msg.get("note", "")))
                        log.info("feedback fid=%s vote=%s note=%s", fid, msg.get("vote"), bool(msg.get("note")))
                        await training_hint(sock)
                        if step:
                            await show_step(sock, step)
                        continue
                    if msg.get("type") == "daydream_vote" and dd_on:   # 👍/👎 on a daydream answer → its score card
                        did, v = str(msg.get("ddid", ""))[:64], str(msg.get("vote", ""))
                        ok = await asyncio.to_thread(daydream_score.vote, did, v)
                        if dd_examples is not None and v in ("up", "down"):
                            await asyncio.to_thread(dd_examples.vote, did, v, dd_cfg["training"]["min_score"])
                        log.info("daydream vote %s ok=%s", msg.get("vote"), ok)
                        continue
                    if phone_user in chatdoc.USERS and str(msg.get("type", "")).startswith("doc_"):
                        await doc_message(phone_user, msg)
                        continue
                    dd_activity["at"] = time.time()
                    replay_of = msg.get("replay_of") if isinstance(msg.get("replay_of"), int) else None
                    text = directives.prepare(str(msg.get("text", "")).strip()[:directives.MAX_CHARS])   # long paste: saved whole, Echo gets a note
                    seen = camera_pictures(msg)   # Show Echo (the owner's tablet): pictures taken while he spoke, never stored
                    # "Ask Echo about this document": only a linked device, only that person's own documents
                    doc_ask = msg.get("doc") if phone_user and isinstance(msg.get("doc"), str) else None
                    task = phone_task(msg) if phone_user else None   # calls & texts on the owner's device: prep / notes / draft
                    if phone_user == "owner" and text and (grp := group_talk(msg)):
                        await group_reply(sock, text, grp)   # "Echo joins in" (speakerphone): nothing from it is kept
                        continue
                    # who said it, from the voice (spoken messages only); anything that isn't a known profile is ignored
                    speaker = msg.get("speaker") if msg.get("speaker") in (*speakers.profiles, "unknown") else None
                    if phone_user:   # the linked phone's owner, decided on the Mac when it was linked
                        speaker = phone_user
                    if not text:
                        continue
                    rec = cws.TurnRecord()
                    recall_info.clear()
                    _tid, _ts = last_turn_row()
                    cache_state = keeper.state(SCHED.cache_disturbed, _ts)   # Phase 7: was the conversation still cached?
                    try:   # Stage 2a shadow mode: decision recorded only, nothing acts on it
                        rec.plan = controller.classify(text, known_names()).as_record()
                    except Exception as e:  # noqa: BLE001
                        log.warning("controller failed: %s", type(e).__name__)
                    last_turn["at"] = time.time()   # someone is talking: no note-writing now
                    if (tw := turn_warm_task["t"]) and not tw.done():
                        tw.cancel()                 # a warm-up for the previous reply is not needed any more: this message is being answered
                    if (stopped := SCHED.turn_started()):   # conversation first: background LLM work stops right now
                        log.info("background work paused for the conversation: %d request(s) stopped", stopped)
                    # "This is the owner" / "This is the loved one", said out loud: that phrase is a fresh room-mic sample of their voice
                    # (the owner, 2026-10-31). Only for people who already have a profile (the loved one's was made with her consent).
                    if speaker and not phone_user and (named := self_named(text)) and named in speakers.profiles:
                        last = voice["last"]
                        sc = (last or {}).get("scores", {})
                        other = max((v for k, v in sc.items() if k != named), default=0.0)
                        clearly_other = other >= speakers.threshold and other - sc.get(named, 0.0) >= 0.15   # a joke? skip
                        if last and time.time() - last["at"] < 30 and not clearly_other:
                            try:
                                n = await asyncio.to_thread(speakers.add_live, named, last["emb"], "said")
                                log.info("voice: room print added for %s (said their name), %d live", named, n)
                            except Exception as e:  # noqa: BLE001
                                log.warning("voice sample failed: %s", type(e).__name__)
                            voice["last"] = None
                        speaker, voice["check"] = named, None   # they told me who they are
                        voice["who"] = {"name": named, "at": time.time()}
                        if named == "owner":
                            voice["confirmed_until"] = time.time() + CONFIRMED_S
                    chk = voice["check"]
                    if chk and time.time() - chk["at"] < 180:   # the answer to my "Is that you, the owner?"
                        voice["check"] = None
                        if VOICE_YES.match(text):
                            n = await asyncio.to_thread(speakers.add_live, "owner", chk["emb"], "confirmed")
                            log.info("voice: room print added for owner (confirmed), %d live", n)
                            voice["who"] = {"name": "owner", "at": time.time()}
                            voice["confirmed_until"] = time.time() + CONFIRMED_S
                            say = "Thanks, the owner. I'll know your voice better now."
                            store.add_turn("user", text, speaker)
                            store.add_turn("assistant", say)
                            await sock.send_json({"type": "reply", "text": say, "expression": "smiling", "intensity": 0.3})
                            SCHED.spoken_until(time.time() + speech_seconds(say))
                            await sock.send_json({"type": "state", "state": "idle"})
                            done(rec, "voice_confirm", speaker)
                            continue
                    now = time.time()
                    heard_how = "voice" if speaker and speaker != "unknown" else ("typed" if not speaker else "unknown")
                    if speaker and speaker != "unknown":                 # recognised: this is who I'm talking with now
                        voice["who"] = {"name": speaker, "at": now}
                    elif speaker == "unknown" and (w := voice["who"]) and now - w["at"] < STICKY_S:
                        speaker, w["at"] = w["name"], now                  # unclear phrase, same conversation: still them
                        heard_how = "sticky"
                        log.info("voice: unclear, still %s (same conversation)", speaker)
                    if replay_of is None and (csay := crisis.check(text, speaker)):    # 2026-11-25: anyone in danger gets 988 / 911 first, with no model and no plugin
                        log.info("crisis: instant answer #%d (speaker %s)", crisis.count, speaker or "?")
                        store.add_turn("user", text, speaker)
                        crisis_mod.record_span(store, time.time())      # this conversation never becomes a memory or a dream
                        accum.stop("crisis")                            # an interview in progress stops: the person comes first
                        await plain_reply(csay, "concerned")
                        if (calert := crisis.alert_for(speaker, heard_how)) and time.time() - crisis_alert_at["at"] > 30 * 60:     # the loved one (or an unrecognised voice) -> the owner gets a text, at most one every 30 minutes, never her words
                            crisis_alert_at["at"] = time.time()
                            try:
                                from echolink import notify as _notify
                                log.info("crisis alert to the owner: %s", await asyncio.to_thread(_notify.send, "crisis_alert", calert, urgent=True))
                            except Exception as e:  # noqa: BLE001  (the answer to the person has already been given)
                                log.warning("crisis alert failed: %s", type(e).__name__)
                        done(rec, "crisis", speaker)
                        continue
                    if replay_of is None:       # Echo Accumulator (the owner 2026-11-25): onboarding commands, the original-user warning, and an interview in progress
                        try:
                            ar = await accum_turn(text, speaker, heard_how, bool(phone_user))
                        except Exception as e:  # noqa: BLE001
                            log.warning("accumulator turn failed: %s", type(e).__name__)
                            ar = None
                        if ar:
                            # NOT stored in Echo's conversation (no add_turn, no trainer record, no pinned/edim): interviews live in their own vault and reach
                            # memory or dreams only when a person approves it
                            say = ar["say"]
                            await sock.send_json({"type": "reply", "text": say, "expression": "attentive", "intensity": 0.3})
                            SCHED.spoken_until(time.time() + speech_seconds(say))
                            await sock.send_json({"type": "state", "state": "idle"})
                            done(rec, "accumulator", speaker)
                            continue
                    if replay_of is None and (imp := chatimport.wants_import(text)):   # "import ChatGPT" / "import Muse" (the owner 2026-11-15)
                        try:
                            say = await asyncio.to_thread(chatimport.run, imp, speaker if speaker in ("owner", "loved_one") else None, answer_book, ROOT, teacher_roster)
                        except Exception as e:  # noqa: BLE001
                            log.warning("chat import failed: %s", type(e).__name__)
                            say = "Something went wrong while importing, so nothing was changed. Please try again."
                        store.add_turn("user", text, speaker)
                        store.add_turn("assistant", say)
                        await sock.send_json({"type": "reply", "text": say, "expression": "smiling", "intensity": 0.3})
                        SCHED.spoken_until(time.time() + speech_seconds(say))
                        await sock.send_json({"type": "state", "state": "idle"})
                        done(rec, "chat_import", speaker)
                        continue
                    if replay_of is None:
                        if goals_book is not None and not goals_from_claude(text):   # Evolution item 4: close/mention/add goals, then let them bid before Awareness cycles
                            try:
                                goals_book.observe(text, speaker)
                                if edim.aw is not None:
                                    edim.aw.post_many(goals_book.bids(speaker if speaker and speaker != "unknown" else None))
                            except Exception as e:  # noqa: BLE001  (advisory: never breaks a turn)
                                log.warning("goals error: %s", type(e).__name__)
                        edim.user(text, speaker, heard_how)   # EDIM/awareness observe every message (rules, < 1 ms; off = no-op)
                        if pinned.mode != "off":
                            try: pinned.user(text, speaker)
                            except Exception as e:  # noqa: BLE001  (advisory)
                                log.warning("pinned error: %s", type(e).__name__)
                    else:
                        edim.skip()                           # a replay: no stale note from the previous message
                    if dd_on and replay_of is None and daydream.is_undo_training(text):   # back to the last good model
                        store.add_turn("user", text, speaker)
                        back = await asyncio.to_thread(daydream_train.Versions().undo)
                        if back:
                            await plain_reply(f"Okay. I'm going back to my previous model, {back['to']}. I'll restart in a "
                                              f"few seconds; give me half a minute.", "attentive")
                            daydream_train.restart_core()
                        else:
                            await plain_reply("There's no training to undo: I'm still on the model I started with.")
                        done(rec, "daydream_undo_training", speaker)
                        continue
                    if dd_on and replay_of is None and daydream.is_report(text):   # "daydream report": the trends
                        store.add_turn("user", text, speaker)
                        say = await asyncio.to_thread(lambda: daydream_score.report_text(daydream_score.report()))
                        await plain_reply(say, "attentive")
                        done(rec, "daydream_report", speaker)
                        continue
                    if dd_on and replay_of is None:   # "daydream" / "wake up" (core/daydream.py)
                        starts, task = daydream.parse_start(text)
                        if dds.state != "idle" and daydream.is_stop(text):
                            if dds.state == "working" and dds.result:   # the Observatory sees it end
                                asyncio.create_task(dds.report(dds.result, "stopped"))
                            dds.leave()
                            store.add_turn("user", text, speaker)
                            await plain_reply(daydream.LEAVE_STOPPED)
                            await daydream_hint(sock, "idle")
                            done(rec, "daydream_stop", speaker)
                            continue
                        if dds.state == "waiting" and not starts:
                            starts, task = True, text
                        if starts:
                            hush()
                            store.add_turn("user", text, speaker)
                            if dds.state == "working":
                                await plain_reply("I'm still daydreaming about the last one. Say \"wake up\" to stop it.")
                            elif not task:
                                dds.enter(waiting=True)
                                await plain_reply(daydream.ENTER_ASK, "attentive")
                            else:
                                dds.enter(waiting=False)
                                await plain_reply(daydream.ENTER, "attentive")
                                await sock.send_json({"type": "state", "state": "thinking"})
                                dds.job = asyncio.create_task(daydream_job(task, speaker))
                            await daydream_hint(sock, dds.state)
                            done(rec, "daydream", speaker)
                            continue
                    if replay_of is None and (step := trainer.handle(text)):   # testing / "Train Echo" / yes-no / pick a fix
                        hush()
                        store.add_turn("user", text, speaker)
                        await show_step(sock, step)
                        done(rec, "trainer", speaker)
                        continue
                    music_say = None
                    if (genre := music.add_request(text)):
                        added = await asyncio.to_thread(music.add_genre, music_list, genre)
                        music_say = (f"Okay, {genre} is on my music list now." if added else f"{genre.capitalize()} is already on my music list.")
                    elif (follow_say := followme.apply_command(ROOT, speaker, text)) is not None:   # "follow me" / "follow the loved one" / "stop following" (the outside camera looks for that person's face and follows)
                        music_say = follow_say
                    elif (greet_say := greetings.apply_command(ROOT, speaker, text)) is not None:   # "stop the greetings" / "turn greetings back on" (the loved one or the owner, only their own switch)
                        music_say = greet_say
                    elif hearing.asks_start(text):   # 2026-11-03: listen with me through the room mic
                        hear.start(speaker if speaker and speaker != "unknown" else "owner", along.get("vid") or "")
                        await sock.send_json({"type": "hear", "on": True})
                        asyncio.get_running_loop().run_in_executor(hear_pool, hear.warm)   # ready for the first split
                        n = hear.library.count()
                        music_say = ("Okay, I'm listening with you through the microphone. I'll stay quiet; ask me what I "
                                     "hear anytime, and say \"stop listening\" when we're done." +
                                     ("" if n else " I don't know any songs by ear yet, so tell me what one is and I'll remember it."))
                    elif hear.active() and hearing.asks_stop(text):
                        sess = hear.stop()
                        await sock.send_json({"type": "hear", "on": False})
                        music_say = hear.summary(sess) if sess else "Okay."
                        asyncio.get_running_loop().run_in_executor(hear_pool, hear.release_now)   # GPU back to my voice
                    elif (hear.active() and hear.session and hear.session.guess and browser.is_yes(text) and
                          "Is that right?" in next((t["content"] for t in reversed(store.recent_turns(2))
                                                    if t["role"] == "assistant"), "")):
                        music_say = await asyncio.get_running_loop().run_in_executor(hear_pool, hear.confirm_guess)
                    elif hear.active() and (who := hearing.teaching_who(text)):   # part 3: "that's Donald Fagen singing"
                        music_say = await asyncio.get_running_loop().run_in_executor(hear_pool, hear.teach_who, *who)
                    elif hear.active() and (role := hearing.asks_who(text)):     # "who's on drums?"
                        music_say = await asyncio.get_running_loop().run_in_executor(hear_pool, hear.who, role)
                    elif hear.active() and (taught := hearing.teaching(text)):
                        music_say = await asyncio.get_running_loop().run_in_executor(hear_pool, hear.teach, *taught)
                    elif hear.active() and (hearing.asks_what(text) or browser.asks_now_playing(text)):
                        music_say = await asyncio.get_running_loop().run_in_executor(hear_pool, hear.describe_now)
                    elif (recap := hear.recap(text)):   # 2026-11-04: "who was that?" right after "stop listening"
                        music_say = recap
                    elif browser.asks_now_playing(text):   # 2026-11-03: from Chrome, not from what I last opened
                        music_say = await now_playing()
                    elif (vid := music.listen_request(text)):
                        busy = music_lock.locked()
                        asyncio.create_task(listen_job(vid, speaker if speaker and speaker != "unknown" else "owner"))
                        music_say = ("I'll listen to that as soon as I finish the song I'm on." if busy else
                                     "I'll check it's music on my list, then listen. It takes a minute or two; I'll tell you when I'm done.")
                        log.info("music request id=%s", vid)
                    if music_say:
                        hush()
                        store.add_turn("user", text, speaker)
                        store.add_turn("assistant", music_say)
                        fid = trainer.record(text, music_say, speaker, replay_of)   # commands can be wrong too: 👍/👎
                        await sock.send_json({"type": "reply", "text": music_say, "expression": "smiling", "intensity": 0.3,
                                              **({"fid": fid} if fid else {})})
                        SCHED.spoken_until(time.time() + speech_seconds(music_say))
                        await sock.send_json({"type": "state", "state": "idle"})
                        done(rec, "music", speaker)
                        continue
                    # "Yes, let's do it." right after I offered to open/play something: do exactly that (2026-11-02)
                    offer = pending_offer.get("act") if time.time() - pending_offer.get("at", 0) < OFFER_S else None
                    pending_offer.clear()
                    if cstate.data.get("offer"):
                        cstate.offer(None)
                    from_offer = offer if offer and browser.is_yes(text) else None
                    recent_words = " ".join(t["content"] for t in store.recent_turns(6))   # "them" = who we talked about
                    act = (from_offer or (asked and browser.answer(text, asked)) or browser.parse_close(text, last_opened)
                           or browser.parse_play(text, speaker, recent=recent_words, last_play=last_play) or browser.parse(text))
                    if asked:
                        cstate.set("which_one", None)
                    asked = {}
                    if act:   # "open the loved one's YouTube": done here, the LLM never picks an address
                        say = await perform(act, speaker)
                        asked = act.answers or {}
                        if asked:
                            cstate.set("which_one", {"at": time.time(), "answers": asked})
                        if from_offer:
                            rec.hints.append("yes_to_offer")
                        store.add_turn("user", text, speaker)
                        store.add_turn("assistant", say)
                        fid = trainer.record(text, say, speaker, replay_of)
                        await sock.send_json({"type": "reply", "text": say, "expression": act.expression,
                                              "intensity": 0.3 if act.expression != "neutral" else 0.0,
                                              **({"fid": fid} if fid else {})})
                        SCHED.spoken_until(time.time() + speech_seconds(say))
                        await sock.send_json({"type": "state", "state": "idle"})
                        done(rec, "browser", speaker)
                        continue
                    # Feelings and subjects that open a plugin (the owner 2026-11-25): "I'm sad" -> Mental Wellness, God -> church, "I'm hungry" -> offer the Meal Planner
                    topic_note = None
                    if replay_of is None:
                        try:
                            if topic_offer.get("pid") and time.time() - topic_offer["at"] < 300 and re.fullmatch(r"\W*(?:yes|yeah|yep|yup|sure|ok|okay|please|please do|go ahead|do it|open it|yes please|sounds good|that would be great)\W*", text, re.I):
                                pid_, topic_offer["pid"] = topic_offer["pid"], None
                                if (od := await topic_open(pid_, sock, bool(phone_user))):
                                    store.add_turn("user", text, speaker)
                                    await plain_reply(f"Okay, I opened the {od['name']}.", "smiling")
                                    done(rec, "topic_open", speaker)
                                    continue
                            elif (tr := await asyncio.to_thread(plugins.topic_for, text)):
                                if tr["action"] == "open":
                                    if (od := await topic_open(tr["plugin"], sock, bool(phone_user))) and tr["note"]:
                                        topic_note = tr["note"]
                                elif tr["plugin"] in plugins._loaded() or any(i["id"] == tr["plugin"] for i in plugins._catalog()["items"]):
                                    topic_offer.update(pid=tr["plugin"], at=time.time())
                                    topic_note = tr["note"] or None
                        except Exception as e:  # noqa: BLE001
                            log.warning("plugin topic failed: %s", type(e).__name__)
                    # NewTricks on demand (the owner, 2026-11-13): the message is for an approved plugin that is not loaded: load it now (it unloads itself when idle)
                    if replay_of is None:
                        try:
                            if (od := await asyncio.to_thread(plugins.demand, text)):
                                await sock.send_json({"type": "plugin_ondemand", "id": od["id"], "name": od["name"], "unloaded": [u["name"] for u in od["unloaded"]]})
                        except Exception as e:  # noqa: BLE001
                            log.warning("on-demand plugin failed: %s", type(e).__name__)
                    # NewTricks fast path: a command the active plugin answers itself (a dice roll, "read Psalm 23") skips the language model
                    # (its prompt re-read is what takes seconds to a minute); the plugin says null when it isn't sure and Echo answers as usual
                    if replay_of is None and (fp := await asyncio.to_thread(plugins.fast_reply_ex, text)) is not None:
                        say, fexpr, fpid, fopen = fp
                        store.add_turn("user", text, speaker)
                        store.add_turn("assistant", say)
                        fid = trainer.record(text, say, speaker, replay_of)
                        await sock.send_json({"type": "reply", "text": say, "expression": fexpr, "intensity": 0.3 if fexpr != "neutral" else 0.0,
                                              **({"fid": fid} if fid else {})})
                        SCHED.spoken_until(time.time() + speech_seconds(say))
                        if fopen:        # the plugin asked for one of its screens ("show me the birthday paradox"): the tablet opens it in its side pane, the Mac in the right-half window
                            if phone_user:
                                await sock.send_json({"type": "panel", "kind": "plugin", "id": fpid, "screen": fopen})
                            else:
                                await open_plugin_pane(fpid, fopen)
                        await sock.send_json({"type": "state", "state": "idle"})
                        done(rec, "plugin_fast", speaker)
                        continue
                    # 2026-11-03: "Can you show me the picture?" / a yes to my offer to show it → the photo on screen
                    prev_reply = next((t["content"] for t in reversed(store.recent_turns(2)) if t["role"] == "assistant"), "")
                    showing = time.time() - last_photo.get("shown", 0) < PHOTO_S
                    # 2026-11-05 (the owner): a photo I put up closes by itself when the talk moves to something else
                    if showing and last_photo.pop("keep_once", None):
                        pass   # a flower I just gave stays for their answer ("Thank you, Echo!")
                    elif showing and not (showphoto.asks_to_close(text, True) or showphoto.asks_to_show(text)):
                        try:
                            pend = curiosity.pending() or {}
                            if showphoto.moved_on(text, showphoto.description(store, last_photo.get("sha")), prev_reply,
                                                  str(pend.get("id", "")).startswith("photo:")):
                                last_photo.pop("shown", None)
                                showing = False
                                await sock.send_json({"type": "photo_close"})
                                log.info("photo closed: the conversation moved on")
                        except Exception as e:  # noqa: BLE001
                            log.warning("photo auto-close failed: %s", type(e).__name__)
                    # 2026-11-11 (the owner): "show me a picture of the Eiffel Tower" on the tablet is the WORLD, not his photo
                    # collection: pictures + a short description go in the right pane (Wikipedia/Commons)
                    web_pic = None
                    if phone_user and (subj := imagesearch.subject(text)) and showphoto.pick(subj, store, None) is None:
                        try:
                            web_pic = (subj, await asyncio.to_thread(imagesearch.lookup, subj))
                        except Exception as e:  # noqa: BLE001
                            log.info("image lookup failed: %s", type(e).__name__)
                            web_pic = (subj, [])
                    if web_pic:
                        subj, items = web_pic
                        say = imagesearch.spoken(items, subj)
                        hush()
                        if items:
                            await sock.send_json({"type": "panel", "kind": "images", "title": items[0]["title"], "items": items})
                        store.add_turn("user", text, speaker)
                        store.add_turn("assistant", say)
                        await sock.send_json({"type": "reply", "text": say, "expression": "neutral" if not items else "smiling",
                                              "intensity": 0.0 if not items else 0.3})
                        SCHED.spoken_until(time.time() + speech_seconds(say))
                        await sock.send_json({"type": "state", "state": "idle"})
                        done(rec, "web_picture", speaker)
                        continue
                    if showphoto.asks_to_close(text, showing) or showphoto.asks_to_show(text) or (
                            browser.is_yes(text) and showphoto.offered(prev_reply)):
                        last = last_photo.get("sha") if time.time() - last_photo.get("at", 0) < PHOTO_S else None
                        if showphoto.asks_to_close(text, showing):
                            last_photo.pop("shown", None)
                            say, expr = "Okay, I've put it away.", "neutral"
                            await sock.send_json({"type": "photo_close"})
                        # "Sure, show it to me" names nothing: the picture is the one I just offered (the owner, 2026-11-10)
                        elif not (sha := showphoto.pick(text, store, last) or (
                                showphoto.pick(prev_reply, store, last, tie_ok=True) if showphoto.PHOTO_TALK.search(prev_reply or "") else None)):
                            say, expr = "Which picture would you like to see? Tell me a little about it, like who's in it.", "neutral"
                        else:
                            try:
                                ok = photos.view_path(sha + ".jpg").exists()
                            except Exception:  # noqa: BLE001 (photo drive not connected)
                                ok = False
                            if ok:
                                last_photo.update(sha=sha, at=time.time(), shown=time.time(), shown_sha=sha)
                                say, expr = "Here it is.", "smiling"
                                await sock.send_json({"type": "photo", "url": f"/api/photos/view/{sha}.jpg"})
                            else:
                                say, expr = "I can't reach my photos right now. The photo drive may not be connected.", "neutral"
                        hush()
                        store.add_turn("user", text, speaker)
                        store.add_turn("assistant", say)
                        fid = trainer.record(text, say, speaker, replay_of)
                        await sock.send_json({"type": "reply", "text": say, "expression": expr,
                                              "intensity": 0.3 if expr != "neutral" else 0.0, **({"fid": fid} if fid else {})})
                        SCHED.spoken_until(time.time() + speech_seconds(say))
                        await sock.send_json({"type": "state", "state": "idle"})
                        done(rec, "photo", speaker)
                        continue
                    fact = parse_remember(text)
                    if fact:
                        teller = speaker if speaker and speaker != "unknown" else None
                        m, dup = store.add(Memory(content=fact, source=f"{teller or 'owner'}:chat", told_by=teller))
                        check_conflicts_later(m, dup)
                        rec.remembered = True
                        await sock.send_json({"type": "memory_saved", "memory": m.model_dump(), "duplicate": dup})
                    await sock.send_json({"type": "state", "state": "thinking"})
                    # Story threads (the owner, 2026-10-31): an answer to my question gets a thoughtful reply about that same
                    # story and ONE follow-up question the model writes from what it knows about the topic (up to 2, then a
                    # warm close); never "tell me about another trip". Answers become suggestions on My memories.
                    follow_hint = None
                    if (q := curiosity.take_answer(speaker, text)):   # the owner answered my life question → reviewed later
                        if (gid := mem_gaps.gap_id(q)) is not None:   # an objective the owner approved: answered now
                            learning.decide(gid, "done", "owner:answered")
                        curiosity.queue_answer(q, text)
                        follow_hint = curiosity.start_thread(q["text"], speaker, q.get("period"),
                                                             photo=str(q.get("id", "")).startswith("photo:"), answer=text)
                    else:
                        last_reply = next((t["content"] for t in reversed(store.recent_turns(4)) if t["role"] == "assistant"), "")
                        if (f := curiosity.follow(speaker, text, last_reply)):
                            follow_hint, ans = f
                            curiosity.queue_answer(ans, text, teller="loved_one" if speaker == "loved_one" else None)
                    not_done = browser.wants_action(text) and not tools.urls_in(text)   # "open/play …" but no command matched
                    if not_done:
                        hush()
                    ask = (None if follow_hint or curiosity.in_thread()
                           or (time.time() < quiet["until"] and not ASK_ME.search(text))   # not right after a command
                           else curiosity.maybe_ask(speaker, text))
                    ask_held = None
                    if ask and not ASK_ME.search(text) and not (held := edim.curiosity_ok())[0]:   # EDIM: not a good moment
                        log.info("curiosity question held by EDIM: %s", held[1])                  # (asked at a later pause)
                        ask, ask_held = None, held[1]
                    # 2026-11-05 (the owner): a flower as a gift of appreciation (asked for, or after kindness: once a day)
                    gift = None
                    if not not_done:
                        try:
                            if (gift := flowers.decide(speaker, text)):
                                ask = None   # no life question on top of a gift
                                if gift.sha:
                                    try:
                                        if not photos.view_path(gift.sha + ".jpg").exists():
                                            gift.sha = None
                                    except Exception:  # noqa: BLE001 (photo drive not connected → the emoji)
                                        gift.sha = None
                        except Exception as e:  # noqa: BLE001
                            log.warning("flower gift failed: %s", type(e).__name__)
                            gift = None
                    # CA 2.0 Phase 7 (core/executive.py): one plan for this message, every decision with its reason.
                    # Memory search: a real follow-up ("what season was it taken in?") is searched with the previous
                    # message (Phase 3); "It's freezing in here" is not a follow-up (11-03: it pulled in bridge photos).
                    xplan, query = executive.plan_turn(text, focus.previous_user(store), rec.plan.get("kind", "chat"),
                                                       rec.plan.get("why"), not_done, cache_state)
                    qvec = await asyncio.to_thread(embedder.query, query) if embedder and query else None   # ~15 ms
                    cand, check_voice = voice["candidate"], False
                    if (speaker == "unknown" and cand and time.time() - cand["at"] < 60 and not ask and not not_done
                            and not follow_hint
                            and time.time() - voice["asked_at"] >= ASK_EVERY_S and not trainer.busy
                            and time.time() >= voice["confirmed_until"]):
                        check_voice = True
                    hint = (browser.NOT_DONE if not_done else
                            (follow_hint or (curiosity_hint(ask) if ask else (VOICE_ASK if check_voice else ""))))
                    if gift:
                        hint = (hint + "\n\n" if hint else "") + gift.hint(speaker)
                    messages = build_messages(text, speaker, qvec, hint, query=query)
                    if gift:   # the flower is on screen as he starts to talk
                        if gift.sha:
                            last_photo.update(sha=gift.sha, at=time.time(), shown=time.time(), shown_sha=gift.sha, keep_once=True)
                            await sock.send_json({"type": "photo", "url": f"/api/photos/view/{gift.sha}.jpg", "caption": gift.card()})
                        flowers.given(gift, shown=bool(gift.sha))
                        log.info("flower given to %s (%s, %s)", gift.who, "asked" if gift.asked else "appreciation",
                                 "photo" if gift.sha else "emoji")
                    rec.hints = [n for n, on in (("follow", follow_hint), ("ask", ask), ("not_done", not_done), ("flower", gift),
                                                 ("voice_ask", check_voice), ("referential", query not in (text, "")),
                                                 ("ask_held", ask_held)) if on]
                    rec.memory_ids, rec.recall_ms = list(recall_info.get("ids", [])), recall_info.get("ms")
                    if recall_info.get("insight"):
                        rec.insight_ids = [recall_info["insight"]["id"]]
                        rec.hints.append("insight")
                    turn_photo, asked_photo = None, False
                    try:   # 2026-11-03: the photo this turn is about, for a later "show me the picture"
                        if ask and ask.get("photo_shas"):   # a dream question about photos: the first is shown with it
                            ps = ask["photo_shas"][0]
                        elif ask and str(ask.get("id", "")).startswith("photo:") and ask.get("memory_id"):
                            row = store.db.execute("SELECT source FROM memories WHERE id = ?", (ask["memory_id"],)).fetchone()
                            ps = showphoto.sha_of(row[0]) if row else None
                        else:
                            ps = showphoto.top_photo(getattr(recall_info.get("res"), "hits", None))
                        if ps:
                            last_photo.update(sha=ps, at=time.time())
                            turn_photo = ps
                            asked_photo = bool(ask and (str(ask.get("id", "")).startswith("photo:") or ask.get("photo_shas")))
                    except Exception as e:  # noqa: BLE001
                        log.warning("photo tracking failed: %s", type(e).__name__)
                    try:   # diagnostics only: a fingerprint of each part, never the text. If the start of the prompt changes between turns, Echo must re-read it all (30-40 s)
                        import hashlib
                        _h = lambda x: hashlib.sha1(str(x).encode()).hexdigest()[:6]
                        log.info("prompt parts: system %s (%d chars), history %d msgs %s, tools %s, parts %s %s", _h(messages[0]["content"]), len(messages[0]["content"]),
                                 max(0, len(messages) - 2), _h([m["content"] for m in messages[1:-1]]), "yes" if "tools" in rec.hints or tools.wants_tools(text) else "no",
                                 parts_fp["v"] or "-", _mem_note())
                    except Exception:  # noqa: BLE001
                        pass
                    rec.meaning_search = (qvec is not None) if embedder else None
                    try:   # Stage 4a: how well memory grounds this answer (recorded only)
                        g_now = grounding.label(recall_info.get("res"), rec.plan.get("kind"))
                        rec.grounding = g_now.as_record()
                        edim.grounding_gap(g_now.gap)   # Orion Stage 1: the raw gap beside the prediction error (labels unchanged)
                    except Exception as e:  # noqa: BLE001
                        log.warning("grounding failed: %s", type(e).__name__)
                    # Stage 4b (the owner OK'd 2026-11-01): nothing / only loose matches in memory → a one-time note so I say
                    # "I don't remember" or "I think…" instead of guessing. ECHO_GROUNDING_NOTES=0 turns it off.
                    note = grounding.note(rec.grounding.get("label")) if xplan.may("grounding") else ""
                    if note:
                        messages[-1]["content"] += "\n\n" + note
                        rec.hints.append("grounding_" + rec.grounding["label"])
                        xplan.fired("grounding")
                    elif edim.precision_on and recall_info.get("ids") and edim.fe.ledger.low("retrieval"):
                        # Orion Stage 2: retrieval has been wrong lately (precision < 0.3): hedge or verify, never veto
                        messages[-1]["content"] += "\n\n" + grounding.INFERRED_NOTE
                        rec.hints.append("precision_hedge")
                    # CA 2.0 Phase 6: metacognition checks (core/metacog.py) — a name no photo memory supports; a challenge
                    if xplan.may("name_check") and xplan.may("correction_check") and xplan.may("count_check"):
                        res_now = recall_info.get("res")
                        photos_found = [h.memory.content for h in (getattr(res_now, "hits", None) or [])
                                        if (h.memory.source or "").startswith("photo:")]
                        if re.search(r"\b(?:photos?|pictures?|pics)\b", text, re.I):   # about the photos: check them all
                            photos_found = [r[0] for r in store.db.execute(
                                "SELECT content FROM memories WHERE source LIKE 'photo:%' AND hidden IS NULL")]
                        pets = frozenset(e["name"].lower() for e in ents.list() if e.get("type") == "pet" and e.get("name"))
                        detail = ""
                        if detail_check and res_now is not None:   # only when notes WERE found (a general question with nothing in memory is left alone)
                            try:
                                ev = [h.memory.content for h in (getattr(res_now, "hits", None) or [])]
                                ev += [x for v in (getattr(res_now, "facts", None) or {}).values() for x in v]
                                if ev:   # + the last few turns, so something said earlier in this conversation counts as known
                                    ev += [r[0] for r in store.db.execute("SELECT content FROM turns WHERE id > ? ORDER BY id DESC LIMIT 6", (store._view_from(),))]
                                    detail = metacog.detail_note(text, ev)
                            except Exception as e:  # noqa: BLE001
                                log.warning("detail check failed: %s", type(e).__name__)
                        for mnote, tag in ((metacog.name_note(text, known_names(), photos_found, pets), "name_check"),
                                           (metacog.correction_note(text, focus.previous_user(store)),
                                            "correction_check"),
                                           (detail, "detail_check"),
                                           (metacog.count_note(text, known_names(), photos_found), "count_check")):
                            if mnote:
                                messages[-1]["content"] += "\n\n" + mnote
                                rec.hints.append(tag)
                                xplan.fired(tag)
                    # CA 2.0 Phase 5: social notes (core/social.py) — "I'm fine" after sad news; a physical need in the room
                    if xplan.may("social"):
                        rows = store.db.execute("SELECT role, content, ts, speaker FROM turns WHERE id > ? ORDER BY id DESC LIMIT 8",
                                                (store._view_from(),)).fetchall()
                        if (snote := social.note(text, [dict(r) for r in reversed(rows)], speaker=speaker)):
                            messages[-1]["content"] += "\n\n" + snote
                            rec.hints.append("social_note")
                            xplan.fired("social")
                    # Phase 1: a question about something said in THIS conversation: what they said minutes ago beats my older notes (found on a copy of the real memory:
                    # "the dog's name" returned the dog in my notes, not the one just mentioned)
                    if conv_bound_on and replay_of is None:
                        try:
                            _ut = [t["content"] for t in store.recent_turns(24) if t["role"] == "user"]
                            _lr = next((t["content"] for t in reversed(store.recent_turns(4)) if t["role"] == "assistant"), "")
                            if conversation_bound(text, _ut, last_reply=_lr):
                                messages[-1]["content"] += ("\n\n[Conversation first: this question is about something said earlier in THIS conversation. I answer from those messages above. "
                                                           "If my older notes name a different person, pet or thing for the same question, the conversation wins; I don't mix them.]")
                                rec.hints.append("conv_first")
                        except Exception as e:  # noqa: BLE001
                            log.warning("conversation-first note failed: %s", type(e).__name__)
                    if conv_bound_on and replay_of is None:   # Phase 1: "what was the first thing I told you": the first messages of this conversation, not the latest topic
                        try:
                            _fn = convrefs_first(text, [t["content"] for t in store.turns_window() if t["role"] == "user"])
                            if _fn:
                                messages[-1]["content"] += "\n\n" + _fn
                                rec.hints.append("first_things")
                        except Exception as e:  # noqa: BLE001
                            log.warning("first-things note failed: %s", type(e).__name__)
                    if presence_on and replay_of is None:   # Phase 5: camera presence (core/presence.py): arrivals feed Awareness; the next reply may carry ONE note
                        try:
                            presence_state.feed(presence_mod.read_events())
                            if getattr(edim, "aw", None) is not None:
                                from core.awareness import Bid as _Bid
                                edim.aw.post_many(presence_state.bids(_Bid))
                            if (pnote := presence_state.note()):
                                messages[-1]["content"] += "\n\n" + pnote
                                rec.hints.append("presence_note")
                        except Exception as e:  # noqa: BLE001
                            log.warning("presence note failed: %s", type(e).__name__)
                    if interrupt_notes.get("next") and replay_of is None:   # Phase 5: one note after being cut off
                        messages[-1]["content"] += "\n\n" + interrupt_notes.pop("next")
                        rec.hints.append("interrupted_note")
                    # Phase 1: a different speaker than the last message (or an unidentified one): don't continue the other person's story as theirs
                    if variety_on and replay_of is None:
                        try:
                            _prev = store.db.execute("SELECT speaker FROM turns WHERE role='user' AND id > ? ORDER BY id DESC LIMIT 1", (store._view_from(),)).fetchone()
                            if _prev is not None and (snote2 := variety.speaker_note(_prev[0], speaker)):
                                messages[-1]["content"] += "\n\n" + snote2
                                rec.hints.append("speaker_change")
                        except Exception as e:  # noqa: BLE001
                            log.warning("speaker note failed: %s", type(e).__name__)
                    if premise_on and replay_of is None:   # a question resting on "7 times 8 is 54": say so first (core/premise.py)
                        try:
                            if (pnote := premise_mod.note(text)):
                                messages[-1]["content"] += "\n\n" + pnote
                                rec.hints.append("premise_note")
                        except Exception as e:  # noqa: BLE001
                            log.warning("premise note failed: %s", type(e).__name__)
                    # Phase 1: variety — name the openers/closers/stock phrases of his last replies so this one differs (core/variety.py; switch variety)
                    if variety_on and replay_of is None:
                        try:
                            if (vnote := variety.note([t["content"] for t in store.recent_turns(10) if t["role"] == "assistant"])):
                                messages[-1]["content"] += "\n\n" + vnote
                                rec.hints.append("variety")
                        except Exception as e:  # noqa: BLE001
                            log.warning("variety note failed: %s", type(e).__name__)
                    # Evolution: arithmetic or a logic check is verified by Lean 4 first; the result rides with the message as a one-time note
                    lean_ack_text = ""
                    if lean_on and replay_of is None and not tools.wants_tools(text) and (lean_kind := leanassist.wants(text)):
                        try:
                            t_lean = time.perf_counter()
                            if lean_kind == "code":   # up to three write-and-fix rounds: say so at once, the wait can be a minute
                                lean_ack_text = "Let me write that and check it in Lean."
                                await sock.send_json({"type": "delta", "text": lean_ack_text + " ", "expression": "attentive", "blinks": 0})
                                lres = await asyncio.to_thread(leanassist.code_loop, cfg.llm.host, cfg.llm.model, text)
                            else:
                                parsed = await asyncio.to_thread(leanassist.formalize, cfg.llm.host, cfg.llm.model, text)
                                lres = await asyncio.to_thread(leanassist.check, parsed)
                            if (lnote := leanassist.note(lres)):
                                messages[-1]["content"] += "\n\n" + lnote
                                rec.hints.append("lean_check")
                            log.info("lean %s kind=%s ok=%s verdict=%s ms=%d", "note" if lnote else "no note",
                                     (lres or {}).get("kind"), (lres or {}).get("ok"), (lres or {}).get("verdict", "-"),
                                     round((time.perf_counter() - t_lean) * 1000))
                        except Exception as e:  # noqa: BLE001  (advisory: Echo answers as before)
                            log.warning("lean assist error: %s", type(e).__name__)
                    if topic_note:      # he said how he feels / what he wants: a plugin was opened or offered (config/plugin_topics.json)
                        messages[-1]["content"] += "\n\n" + topic_note
                        rec.hints.append("plugin_topic")
                    try:   # pinned topic: the story/analogy being made together, offered back whole (mode "on" only)
                        if (cnote := crisis.hint()):      # after a crisis phrase: gentle and brief, no story, for the next 45 minutes
                            messages[-1]["content"] += "\n\n" + cnote
                            rec.hints.append("crisis_care")
                        elif (pnote := pinned.note()):
                            messages[-1]["content"] += "\n\n" + pnote
                            rec.hints.append("pinned_topic")
                        elif (rh := pinned.resume_hint()):     # a plain question mid-story: answer it, then offer to carry on
                            messages[-1]["content"] += "\n\n" + rh
                            rec.hints.append("story_resume")
                        elif (ko := pinned.keep_out_hint()):   # not the story: answer plainly, no story talk, no second offer
                            messages[-1]["content"] += "\n\n" + ko
                            rec.hints.append("story_keep_out")
                    except Exception as e:  # noqa: BLE001
                        log.warning("pinned note error: %s", type(e).__name__)
                    # EDIM (Phase 3): the conversation note, only in mode "on" (shadow/off: nothing is added)
                    if (enote := edim.note()) and xplan.may("dialogue"):
                        messages[-1]["content"] += "\n\n" + enote
                        rec.hints.append("dialogue_note")
                        xplan.fired("dialogue")
                    # Grounding (2026-11-18, core/worldnote.py): the clock when a pause or the words make time matter, and what the camera service logged when the message is about the cameras / outside cats
                    if xplan.may("world"):
                        try:
                            prev_ts = store.db.execute("SELECT MAX(ts) FROM turns WHERE ts < ?", (time.time() - 3,)).fetchone()[0]
                            for wnote, wname in ((worldnote.clock_note(text, prev_ts), "clock_note"), (worldnote.camera_note(text, recent=tuple(r["content"] for r in store.recent_turns(4))), "camera_log_note")):
                                if wnote:
                                    messages[-1]["content"] += "\n\n" + wnote
                                    rec.hints.append(wname)
                                    xplan.fired("world")
                        except Exception as e:  # noqa: BLE001
                            log.warning("world note error: %s", type(e).__name__)
                    # 2026-11-24: "show me the cameras" / "is anyone at the back door?" really LOOKS (a fresh picture from each camera, described by Echo's picture model)
                    if xplan.may("world") and replay_of is None:
                        try:
                            if worldnote.wants_live_look(text, tuple(r["content"] for r in store.recent_turns(4))):
                                lnote = await asyncio.to_thread(worldnote.live_look_note)
                                if lnote:
                                    messages[-1]["content"] += "\n\n" + lnote
                                    rec.hints.append("live_camera_look")
                                    xplan.fired("world")
                        except Exception as e:  # noqa: BLE001
                            log.warning("live camera look error: %s", type(e).__name__)
                    # Evolution item 4: at most one open goal, only at a quiet pause (EDIM's own hold rules), once a day each
                    if goals_book is not None and replay_of is None and not goals_from_claude(text) and not tools.wants_tools(text) \
                            and not text.strip().endswith("?") and (goal_ok := edim.curiosity_ok(follow_up=True))[0]:
                        try:
                            spot = edim.last.get("focus")
                            gpick = goals_book.pick(speaker, getattr(spot, "focus", None) if spot is not None else None)
                            if gpick is not None:
                                messages[-1]["content"] += "\n\n" + goals_book.line(gpick)
                                goals_book.mark_prompted(gpick.id)
                                rec.hints.append("goal_note")
                                log.info("goal note: %s goal, held rules said %s", gpick.kind, goal_ok[1])
                        except Exception as e:  # noqa: BLE001
                            log.warning("goals note error: %s", type(e).__name__)
                    elif goals_book is not None and replay_of is None and goals_book.open():
                        log.info("goal note held: %s", "tools" if tools.wants_tools(text) else "question" if text.strip().endswith("?") else "feelings/topic")
                    # Echo recognition (2026-11-18): one unfamiliar visitor the camera could not name, mentioned to the owner once at a quiet moment (EDIM's hold rules, once per visitor, at most every half hour)
                    if speaker == "owner" and replay_of is None and xplan.may("world") and not text.strip().endswith("?") and edim.curiosity_ok(follow_up=True)[0]:
                        try:
                            if (cand := identity.ask_candidate()) is not None:
                                messages[-1]["content"] += "\n\n" + worldnote.ask_note(cand)
                                rec.hints.append("camera_question")
                                xplan.fired("world")
                        except Exception as e:  # noqa: BLE001
                            log.warning("camera question error: %s", type(e).__name__)
                    # CA 2.0 Phase 8: the owner's own lessons about how to answer news/stories, next to the message (core/development.py)
                    # (not when a social note fired: grief/physical needs come first — 11-03 eval_social: with both notes,
                    #  "I'm fine, really" after a loss got "I'm glad to hear you're doing okay" 2/2)
                    if "social_note" in rec.hints:
                        xplan.modules["style"] = "social_note_first"
                    elif xplan.may("style") and (stnote := development.reminder(
                            text, trainer.lessons(active=True), asking_hint=bool(follow_hint or ask))):
                        messages[-1]["content"] += "\n\n" + stnote
                        rec.hints.append("style_note")
                        xplan.fired("style")
                    # Date / clock sums worked out exactly (core/datecalc.py, the owner 2026-11-01): the model words the answer
                    if xplan.may("date") and (dnote := datecalc.note(text)):
                        messages[-1]["content"] += "\n\n" + dnote
                        rec.hints.append("date_check")
                        xplan.fired("date")
                    # Stage 7b (the owner OK'd 2026-11-01): a question about me → checked facts from my self-model, this once
                    if xplan.may("self_model") and selfmodel.is_self_question(text):
                        try:
                            messages[-1]["content"] += "\n\n" + selfmodel.note(await current_self())
                            rec.hints.append("self_model")
                            xplan.fired("self_model")
                        except Exception as e:  # noqa: BLE001
                            log.warning("self note failed: %s", type(e).__name__)
                    # Section 10 (the owner OK'd 2026-11-18): a question about his own lineage gets the plain facts from his lineage log, this once
                    if xplan.may("lineage") and lineage_log.is_question(text):
                        try:
                            messages[-1]["content"] += "\n\n" + lineage_log.note()
                            rec.hints.append("lineage")
                            xplan.fired("lineage")
                        except Exception as e:  # noqa: BLE001
                            log.warning("lineage note failed: %s", type(e).__name__)
                    pic_seen = bool(seen)   # a picture came with this message (Look / Show Echo): kept with the open story, if any
                    if seen:   # Show Echo: the pictures go with this one message only (not kept in history or memory)
                        messages[-1]["images"] = seen["images"]
                        messages[-1]["content"] += "\n\n" + camera_note(seen, speaker)
                        rec.hints.append("camera")
                        if seen["camera"] == "file" and is_vision_request(text):      # NewTricks Vision: the lean prompt, so the picture fits
                            messages = lean_vision_messages(messages, speaker, text)
                            rec.hints.append("vision_lean")
                    if replay_of is None and is_research_request(text):        # NewTricks research: the page text and tool results need the room, so a short prompt
                        messages = lean_vision_messages(messages, speaker, text, RESEARCH_SYSTEM)
                        rec.hints.append("research_lean")
                    if task:
                        messages[-1]["content"] += "\n\n" + task_note(task, phone_user)
                        rec.hints.append("task_" + task["kind"])
                    # Errands (the owner's device): Echo prepares them, the owner approves each with one tap; money never spent
                    elif phone_user == "owner" and (errands.looks_like_errand(text) or errands.wants_money(text)):
                        try:
                            items = await errands.extract(backend, text) if errands.looks_like_errand(text) else []
                            if items:
                                await sock.send_json({"type": "errands", "items": items})
                            # always: he can text and call (even when nothing could be prepared from this one)
                            messages[-1]["content"] += "\n\n" + errands.errand_note(items, errands.wants_money(text), phone_user)
                            rec.hints.append("errands")
                        except Exception as e:  # noqa: BLE001
                            log.warning("errands failed: %s", type(e).__name__)
                    if doc_ask:
                        try:
                            found = DOCS.relevant(phone_user, doc_ask, text)
                            if found:
                                messages[-1]["content"] += "\n\n" + doc_note(found[0], found[1], phone_user.title())
                                rec.hints.append("document")
                        except Exception as e:  # noqa: BLE001
                            log.warning("document note failed: %s", type(e).__name__)
                    # UCA2 Phase 2: the live workspace for this turn (ids/labels only)
                    ecw = cws.LiveState()
                    ecw.publish("message", current_goal=rec.plan.get("kind"), active_systems=rec.plan.get("needs", []),
                                active_context={"speaker": speaker or "typed"})
                    res_now = recall_info.get("res")
                    ecw.publish("retrieved", retrieved_evidence=list(rec.memory_ids),
                                related_concepts=[e.get("id") for e in (getattr(res_now, "entities", None) or [])])
                    ecw.publish("grounded", confidence=rec.grounding.get("label"))
                    # 2026-11-11 (the owner): weather questions always include the official warnings for home
                    if (weather_wanted(text) if evolution_value("weather_gate", 0) else _WEATHER_Q.search(text)) or tools.is_emergency(text):
                        try:
                            from core import alerts as nws
                            messages[-1]["content"] += "\n\n" + nws.note(await asyncio.to_thread(nws.active))
                        except Exception as e:  # noqa: BLE001
                            log.info("weather alerts unavailable: %s", type(e).__name__)
                            messages[-1]["content"] += ("\n\n[The weather-alert check couldn't be reached just now: say so, and "
                                                        "don't claim there are no alerts.]")
                    # core/tools.py: on web questions Echo may read pages himself (addresses the owner gave only)
                    turn = None
                    tset = permissions.load_settings(tools_cfg)
                    # 2026-11-03: "what do you see on the weather channel?" → read the page I opened (as Chrome shows it)
                    # 2026-11-12 (the owner: weather answers were slow): a plain weather question is answered from the forecast service
                    # (0.7 s, the same data as the weather card) instead of reading weather.com in an invisible Chrome. The page is still
                    # read when he asks about the page, or if the forecast service can't be reached.
                    wx_fast = None
                    if not not_done and (browser._WEATHER_Q.search(text) or noaa.is_weather_ask(text)) and not browser._PAGE_Q.search(text):
                        try:
                            from core import wxnote
                            try:       # NOAA (National Weather Service) first; the other forecast service only if NOAA can't be reached
                                wxd = await asyncio.to_thread(noaa.get, None, False)
                            except Exception:  # noqa: BLE001
                                from echolink import panel as _panel
                                wxd = await asyncio.to_thread(_panel.weather, None, False)
                            wx_fast = wxnote.note(wxd) + ("\n[The weather card beside you shows the week and the NOAA radar map; say so briefly.]" if phone_user else "")
                            if phone_user:     # the tablet's weather card: NOAA conditions, week and radar (never a Wikipedia card)
                                await sock.send_json({"type": "panel", "kind": "weather", "title": "Weather"})
                            elif time.time() - weather_win["at"] > 180:      # the Mac: the same card, in a window on the right half (it refreshes itself)
                                weather_win["at"] = time.time()
                                await asyncio.to_thread(browser.run, browser.Action(say="", url=f"http://127.0.0.1:{cfg.server.port}/weather.html"))
                            messages[-1]["content"] += "\n\n" + wx_fast
                            rec.hints.append("weather_fast")
                        except Exception as e:  # noqa: BLE001
                            wx_fast = None
                            log.info("fast weather unavailable, reading the page: %s", type(e).__name__)
                    page_q = None if (not_done or wx_fast) else browser.page_to_read(text, last_opened)
                    # NewTricks: a plugin may fetch the real text BEFORE I answer (a verse in the message). Then I have what I need and the turn runs
                    # WITHOUT the tool list: the plain prompt is the one the model already has read (a few seconds, not a minute)
                    plugin_auto = ""
                    if replay_of is None:
                        try:
                            plugin_auto = await asyncio.to_thread(plugins.auto_note, text)
                        except Exception as e:  # noqa: BLE001
                            log.warning("plugin auto-run failed: %s", type(e).__name__)
                    if plugin_auto:
                        messages[-1]["content"] += "\n\n" + plugin_auto
                        if (pn := plugins.rules_note(text)):
                            messages[-1]["content"] += "\n" + pn
                        rec.hints.append("plugin_auto")
                    # Answer book: a general question is answered from the book if it was looked up before, otherwise it is searched
                    # on the web first (like a search engine) and kept afterwards. the loved one's MSD material requests are searched too.
                    ab_auto, ab_query, ab_save, ab_material, ab_answered, ab_lean = False, None, False, False, False, False
                    doc_kind = chatdoc.wants(text, speaker) if (phone_user in chatdoc.USERS and replay_of is None and not not_done) else None
                    if doc_kind:
                        messages[-1]["content"] += "\n\n" + answers_mod.DOC_HINT
                        rec.hints.append("chat_document")
                    if phone_user == "loved_one" and (rule := docstyle.rule_from(text)):      # "always put a notes column on my data sheets"
                        try:
                            docstyle.add_rule(rule)
                            rec.hints.append("doc_rule_kept")
                        except Exception as e:  # noqa: BLE001
                            log.warning("document preference not kept: %s", type(e).__name__)
                    if (answers_on and tools_on and tset["enabled"] and hasattr(backend, "chat_stream_tools") and replay_of is None and not plugin_auto and not wx_fast and not not_done
                            and not RESEARCH_NO_TOOLS.match(text or "") and not (phone_user and controller.phone_request(text))
                            and not page_q and rec.plan.get("kind") in ("chat", "reasoning", "research")):
                        try:
                            if doc_kind or answers_mod.is_material(text, speaker):
                                import json as _json
                                try:
                                    _ros = _json.loads(teacher_roster.read_text())
                                except (OSError, ValueError):
                                    _ros = []
                                ab_query = answers_mod.material_query(text, _ros)
                                ab_auto, ab_material = bool(ab_query), True
                                rec.hints.append("material_search" if ab_query else "material_name_blocked")
                            elif (answers_mod.is_general(text) and not worldnote.wants_camera(text)
                                  and not (pinned.story_turn() and not tools.wants_search(text))     # a story line is not a question for the web ("Yes" the band, "JUST" the word)
                                  and not (conv_bound_on and conversation_bound(text, [t["content"] for t in store.recent_turns(24) if t["role"] == "user"],
                                                                                   last_reply=next((t["content"] for t in reversed(store.recent_turns(4)) if t["role"] == "assistant"), "")))
                                  and not tools.urls_in(text) and not tools.is_menu(text) and not tools.is_events(text)
                                  and not tools.is_emergency(text) and not tools.is_lookup(text) and not tools.is_poem(text)
                                  and grounding.label(recall.retrieve(query or text, qvec, speaker, k=3), rec.plan.get("kind")).label not in ("known", "believed")):   # memory clearly has it (even a note already in my instructions, which per-message retrieval skips): no web search
                                ab_save = True
                                hit = None if tools.wants_search(text) else await asyncio.to_thread(answer_book.find, text, None, speaker)
                                can_lean = "research_lean" not in rec.hints and not seen
                                if hit:      # already looked up before: a short prompt, no searching (a few seconds)
                                    if can_lean and not pinned.story_turn():
                                        messages = lean_search_messages(messages, speaker, text)
                                        rec.hints.append("search_lean")
                                    messages[-1]["content"] += "\n\n" + answers_mod.note_for(hit)
                                    rec.hints.append("answer_book")
                                    ab_save, ab_answered = False, True
                                elif not tools.wants_tools(text) or tools.is_astronomy(text):
                                    ab_auto = not tools.wants_tools(text)      # (astronomy keeps its own NASA search; it gets the short prompt too)
                                    ab_query = answers_mod.query(text) if ab_auto else None
                                    ab_lean = True
                                    rec.hints.append("auto_search" if ab_auto else "astro_lean")
                                    if can_lean and not pinned.story_turn():
                                        messages = lean_search_messages(messages, speaker, text)     # a short prompt: seconds, not 40 s
                                        rec.hints.append("search_lean")
                        except Exception as e:  # noqa: BLE001
                            log.warning("answer book failed: %s", type(e).__name__)
                    nasa_task = None
                    sky_state = None
                    if replay_of is None and not not_done and not doc_kind and tools.is_astronomy(text) and answers_mod.is_general(text):
                        nasa_task = asyncio.create_task(nasa_pane(text, phone_user, sock))     # pictures appear while Echo works out the answer
                    if tools_on and tset["enabled"] and hasattr(backend, "chat_stream_tools") and (
                            ab_auto or (tools.wants_tools(text) and not ab_answered and not RESEARCH_NO_TOOLS.match(text or "") and "[Real results fetched" not in plugin_auto and not wx_fast and not (phone_user and controller.phone_request(text))) or page_q):
                        turn = tools.Turn(research=tools.wants_research(text), follow=tset["follow_links"],
                                          max_pages=tset["max_pages"])
                        turn.allow(text, *[t["content"] for t in store.recent_turns(6)])
                        if page_q:
                            turn.allow(page_q[0])
                            turn.live.add(tools._key(page_q[0]))
                            messages[-1]["content"] += "\n\n" + browser.page_note(page_q[1])
                            rec.hints.append("read_open_page")
                        turn.verbatim = tools.is_menu(text) or tools.is_poem(text)
                        turn.question = text   # Stage 6b shadow: the shortcut ranks links by the user's own words
                        if phone_user and tools.is_skywatch(text):
                            sky_state = {"ok": True}      # the tablet's sky chart pane (planets + Moon, with the NASA events under it) instead of the picture cards
                            try:
                                await sock.send_json({"type": "panel", "kind": "sky", "title": "Tonight's Sky"})
                            except Exception as e:  # noqa: BLE001
                                log.info("sky pane skipped: %s", type(e).__name__)
                        elif phone_user and tools.is_sky_tonight(text):
                            sky_state = {}

                            async def _sky_now(t, _st=sky_state):
                                _st["ok"] = await sky_cards(t, sock)
                            turn.on_sky = _sky_now
                        xplan.fired("tools")
                        messages[-1]["content"] += "\n\n" + tools.HINT
                        if ab_material and not doc_kind:
                            messages[-1]["content"] += "\n" + answers_mod.MATERIAL_HINT
                        if (pn := plugins.rules_note(text)):
                            messages[-1]["content"] += "\n" + pn      # NewTricks: the loaded plugin's behaviour rules
                        if tools.is_menu(text):
                            messages[-1]["content"] += "\n" + tools.MENU_HINT
                        elif tools.is_poem(text):
                            messages[-1]["content"] += "\n" + tools.POEM_HINT
                        elif tools.is_astronomy(text):
                            messages[-1]["content"] += "\n" + (pinned.lookup_hint() or tools.ASTRO_HINT)
                            if tools.is_astro_events(text):
                                messages[-1]["content"] += "\n" + tools.ASTRO_EVENTS_HINT + time.strftime(" [Today is %A, %B %-d, %Y. Say \"tonight\" only for something dated today; give the date for anything later.]")
                            elif tools.is_skywatch(text):
                                try:      # the computed sky (where each planet and the Moon are) goes to the model, and the chart opens on the Mac's right half
                                    from core import skychart
                                    messages[-1]["content"] += "\n" + await asyncio.to_thread(skychart.note_for_model)
                                    if not phone_user and time.time() - sky_win["at"] > 180:
                                        sky_win["at"] = time.time()
                                        await asyncio.to_thread(browser.run, browser.Action(say="", url=f"http://127.0.0.1:{cfg.server.port}/sky.html"))
                                except Exception as e:  # noqa: BLE001
                                    log.info("sky chart skipped: %s", type(e).__name__)
                                messages[-1]["content"] += "\n" + tools.SKY_HINT + time.strftime(" [Today is %A, %B %-d, %Y. Say \"tonight\" only for something dated today; give the date for anything later.]")
                        elif tools.is_lookup(text):
                            messages[-1]["content"] += "\n" + tools.LOOKUP_HINT
                        elif tools.is_emergency(text):
                            messages[-1]["content"] += "\n" + tools.EMERGENCY_HINT
                        elif tools.is_events(text):
                            messages[-1]["content"] += "\n" + tools.EVENTS_HINT
                        if (pinned.story_turn() and (lh := pinned.lookup_hint())) and lh not in messages[-1]["content"]:
                            messages[-1]["content"] += "\n" + lh     # story turn: any look-up is background, the story stays the subject
                        if turn.research and tset["follow_links"] != "never":
                            messages[-1]["content"] += "\n" + tools.RESEARCH_HINT.format(n=tset["max_pages"])
                    try:
                        # her name only now and then: allowed if none of his last 5 replies used it
                        recent = [t["content"] for t in store.recent_turns(10) if t["role"] == "assistant"][-5:]
                        parser = StreamParser(trim_opener=xplan.may("style_filter"),   # Phase 8: the owner's lesson 2
                                              emoji=EmojiFilter(*emoji_policy(recent, text)) if emoji_guard_on else None,   # 11-17: emoji as punctuation
                                              allow_name=(gift is not None and gift.who == "loved_one")   # "the loved one, this one's for you"
                                              or not any("loved_one" in r.lower() for r in recent),
                                              block_names=[n for n in social.blocked_names(speaker) + (["the owner"] if gift is None and any("owner" in r.lower() for r in recent) else [])   # 11-12 the owner: "the owner" only now and then: not if one of his last 5 replies used it (as with her name)
                                                           if not (check_voice and n == "the owner")   # you, the owner?" stays
                                                           and not (gift and n.lower() in ({"owner", "owner"} if gift.who == "owner" else {"loved_one"}))])   # "the loved one, this one's for you"
                        parser.ask(text)   # "blink for me" / "smile for me" happen even if the model forgets
                        try:   # the spoken layer (core/spoken.py): what kind of message this was, so the voice can act the reply out the right way
                            spoken.begin_reply("neutral", {i["type"] for i in ((edim.last.get("up").intents if edim.last.get("up") is not None else []) or [])})
                        except Exception:  # noqa: BLE001
                            pass
                        t_start, t_first = time.perf_counter(), None
                        pre = ([{"function": {"name": "web_search", "arguments": {"query": ab_query}}}] if turn and ab_auto and ab_query else []) \
                            or (tools.prefetch_calls(text) if turn else []) or ([{"function": {"name": "read_webpage", "arguments": {
                            "url": page_q[0], "question": text}}}] if turn and page_q else [])
                        ack = lean_ack_text
                        if look_ack and turn and pre:   # a fetch is certain: the wait is 6-40 s, so say so now (spoken and shown)
                            ack = LOOK_UP_ACKS[int(time.time()) % len(LOOK_UP_ACKS)]
                            await sock.send_json({"type": "delta", "text": ack + " ", "expression": "attentive", "blinks": 0})
                            rec.hints.append("look_ack")
                        think_turn = bool(think_hard and not turn and replay_of is None and rec.plan.get("kind") == "reasoning"
                                          and not (code_model and codetask.is_coding(text)) and hasattr(backend, "think_turns"))
                        if think_turn:   # say so at once (spoken and shown), as for a web lookup: the answer takes a while
                            ack = THINK_ACKS[int(time.time()) % len(THINK_ACKS)]
                            await sock.send_json({"type": "delta", "text": ack + " ", "expression": "thoughtful", "blinks": 0})
                            rec.hints.append("think_ack")
                        mesh_text = None
                        if think_turn and mesh_think and (tm := think_messages(messages, speaker, text, rec.plan.get("why") or [])) is not None \
                                and len(text.split()) >= 5 and not re.match(r"(?i)\s*(?:and|so|then|now|what about|how about)\b", text):
                            try:   # only the question itself leaves the Mac, and only if it names nobody (core/meshoffload.py privacy rules); any problem: the Mac does it
                                from core.meshoffload import offload as _mesh
                                if _mesh.enabled() and not _mesh.private(text):
                                    mesh_text = await asyncio.to_thread(_mesh.generate, "think", THINK_SYSTEM.format(who="the person") + "\n\nQuestion: " + text, True, think_budget)
                                    if mesh_text:
                                        rec.hints.append("think_mesh")
                            except Exception as e:  # noqa: BLE001
                                log.warning("mesh thinking skipped: %s", type(e).__name__)
                        words = (tools.stream_with_tools(backend, messages, turn, prefetch=pre,
                                                         max_rounds=0 if ((ab_auto or ab_lean) and not ab_material and not doc_kind and pre) else tools.MAX_ROUNDS) if turn
                                 else backend.chat_stream(code_messages(messages, speaker, text), model=code_model) if code_model and codetask.is_coding(text)
                                 else _say_once(mesh_text) if mesh_text
                                 else backend.chat_stream(messages, think_s=think_budget, think_model=getattr(cfg.llm, "think_model", None),
                                                          think_messages=think_messages(messages, speaker, text, rec.plan.get("why") or [])) if think_turn
                                 else backend.chat_stream(messages))
                        if not turn and replay_of is None and not (code_model and codetask.is_coding(text)) and not mesh_text:
                            # 2026-11-19: Echo must not answer with the person's own words or with its previous reply (core/echoguard.py): only the first few words are held, and only while they could still be a copy
                            prev_reply = next((t["content"] for t in reversed(store.recent_turns(6)) if t["role"] == "assistant"), "")

                            def _again(_m=messages):
                                m2 = [dict(x) for x in _m]
                                m2[-1]["content"] = m2[-1]["content"] + echoguard.HINT
                                return backend.chat_stream(m2)
                            words = echoguard.guard(words, text, prev_reply, _again)
                        async for piece in words:
                            t_first = t_first or time.perf_counter()
                            rec.first_word()
                            delta = parser.feed(piece)
                            spoken.set_expression(parser.expression)
                            if delta:  # words go to the window (and the voice) as they are written
                                await sock.send_json({"type": "delta", "text": delta, "expression": parser.expression,
                                                      "blinks": parser.blinks})
                        reply = parser.finish()
                        reply = reply.model_copy(update={"text": fix_names(reply.text)})    # Echo writes the loved one as L-o-r-i
                        if ack:
                            reply = reply.model_copy(update={"text": ack + " " + reply.text})
                        if parser.leftover.strip():
                            await sock.send_json({"type": "delta", "text": parser.leftover, "expression": parser.expression,
                                          "blinks": parser.blinks})
                    except Exception as e:  # keep the UI alive if the backend fails
                        log.warning("llm error: %s", type(e).__name__)
                        try:   # the window may have closed meanwhile (2026-11-15): don't crash on the error message itself
                            await sock.send_json({"type": "error", "message": ("I couldn't look at that picture. Try a smaller or clearer one." if seen
                                                                               else "My thinking engine isn't responding. Is Ollama running?")})
                            await sock.send_json({"type": "state", "state": "idle"})
                        except Exception:  # noqa: BLE001
                            pass
                        done(rec, "llm_error", speaker)
                        continue
                    if "vision_lean" not in rec.hints and "research_lean" not in rec.hints and "search_lean" not in rec.hints:
                        SCHED.cache_restored()   # this reply just read the whole conversation: it is in the model's cache now (a lean picture turn did not)
                    store.add_turn("user", text, speaker, sent=strip_hints(messages[-1]["content"]))   # as sent, minus one-time notes
                    if answers_on and turn and (turn.hits or turn.sources) and speaker in ("owner", "loved_one"):   # History bar (the owner 2026-11-15)
                        try:
                            if await asyncio.to_thread(answer_book.log_search, speaker, text):
                                for ws in list(phone_socks.get(speaker, [])):
                                    await ws.send_json({"type": "search_history", "items": answer_book.history(speaker)})
                        except Exception as e:  # noqa: BLE001
                            log.warning("search history not kept: %s", type(e).__name__)
                    cited = ""
                    if turn and turn.sources:   # sources kept with the reply, so follow-up questions know the address
                        seen = {s["url"]: s for s in turn.sources}.values()
                        cited = "\n\nSources: " + "; ".join(f"{s['title']} ({s['url']})" for s in seen)
                        await sock.send_json({"type": "sources", "sources": list(seen)})
                        if answers_on and ab_save and not ab_material:   # keep the question and answer for next time
                            try:
                                body = reply.text[len(ack):].lstrip() if ack and reply.text.startswith(ack) else reply.text
                                if await asyncio.to_thread(answer_book.save, text, body, list(seen), speaker):
                                    rec.hints.append("answer_saved")
                            except Exception as e:  # noqa: BLE001
                                log.warning("answer not saved: %s", type(e).__name__)
                    stored_reply = reply.text      # the history keeps what Echo said, not the plain-sentence correction (the model would copy it)
                    if honest_on and replay_of is None and not (turn and turn.calls) and not task and not plugin_auto:   # Phase 1: a promise with nothing behind it gets one plain sentence (core/honesty.py)
                        try:
                            if (hnote := honesty.correction(reply.text, acted=False) or honesty.invented_correction(reply.text, bool(rec.memory_ids))):
                                await sock.send_json({"type": "delta", "text": " " + hnote, "expression": "attentive", "blinks": 0})
                                reply.text = reply.text.rstrip() + " " + hnote
                                rec.hints.append("honesty_note")
                        except Exception as e:  # noqa: BLE001
                            log.warning("honesty check failed: %s", type(e).__name__)
                    store.add_turn("assistant", stored_reply + cited)
                    if doc_kind:   # the loved one asked for a document: draft it now, preview it on her tablet
                        notes = "\n\n".join((pg.get("text") or "")[:1800] for pg in (turn.pages[-2:] if turn else []))
                        asyncio.create_task(doc_make(phone_user, doc_kind, text, notes))
                    if cards_mode != "off" and replay_of is None:   # Phase 2: topic cards (core/cardflow.py): Awareness's focus + EDIM's active thread pick the card
                        try:
                            # the current message plus the person's previous message (EDIM's thread labels were tried first but stay on the old subject
                            # after a change: docs/architecture, Phase 2 findings)
                            prev_user = [t["content"] for t in store.recent_turns(6) if t["role"] == "user"][-2:-1]
                            short_msg = len(text.split()) <= 4
                            topics = prev_user if short_msg else []      # only a very short follow-up ("is that right?") leans on the message before it (was 6 words: a longer new question kept the old card open, 2026-11-28)
                            # Awareness consumer: the active thread EDIM and Awareness are focused on right now (the tuned tracker follows subject changes)
                            snap = edim.d.snapshot() if getattr(edim, "d", None) is not None else {}
                            foc = edim.last.get("focus")
                            act_t = snap.get("active") or {}
                            if short_msg and act_t and (not foc or f"thread:{act_t.get('id')}" in foc.focus[:2]):
                                topics = topics + [act_t.get("label", "")]
                            flow = card_flows.setdefault(speaker or "mac", cardflow.CardFlow())
                            before = flow.shown
                            dec = flow.step(text, [t for t in topics if t], available={k for k, v in plugins._loaded().items() if v.get("enabled") is not False})
                            try:       # decision log (2026-11-28): one line per turn so a mismatch can be checked afterwards; local file only
                                with open(ROOT / "data" / "cards" / "decisions.jsonl", "a") as _f:
                                    _f.write(json.dumps({"at": round(time.time()), "speaker": speaker or "mac", "action": dec["action"], "card": dec["card"], "why": dec["why"],
                                                         "scores": dec.get("scores", {}), "words": len(text.split()), "text": text[:140]}) + "\n")
                            except Exception:  # noqa: BLE001
                                pass
                            rec.hints.append("card_" + dec["action"])
                            card_last.update({**dec, "mode": cards_mode, "speaker": speaker or "mac", "at": time.time()})
                            if cards_mode == "on" and dec["action"] in ("show", "replace", "restore", "close") and PANE.get("id") in (None, "", before):
                                card = flow.card(dec["card"]) or {}
                                if dec["action"] == "close":
                                    if not phone_user:          # the tablet app has no close message for plugin cards yet (needs an APK update)
                                        await asyncio.to_thread(browser.close_window_with, "/plugin.html")
                                        PANE.clear()
                                elif phone_user:
                                    await sock.send_json({"type": "panel", "kind": "plugin", "id": card["plugin"], "screen": card.get("screen", "")})
                                else:
                                    await open_plugin_pane(card["plugin"], card.get("screen", ""))
                        except Exception as e:  # noqa: BLE001
                            log.warning("card flow failed: %s", type(e).__name__)
                    edim.reply(reply.text)
                    if pinned.mode != "off":
                        try:
                            if pic_seen: pinned.add_look(reply.text, "a picture the owner showed")
                            else: pinned.reply(reply.text)
                        except Exception as e:  # noqa: BLE001
                            log.warning("pinned reply error: %s", type(e).__name__)
                    edim.note_reply(rec.memory_ids, (rec.grounding or {}).get("label"), rec.hints)   # Orion Stage 2: the next message scores this reply
                    # quiet-time jobs wait until the reply has been SPOKEN, not just written: the voice is still talking for
                    # about len/14 s after the text is done, and a background LLM job then makes the voice hitch (2026-11-02)
                    last_turn["at"] = time.time() + speech_seconds(reply.text)
                    SCHED.spoken_until(last_turn["at"])
                    if turn_warm_on and hasattr(backend, "warm") and replay_of is None:
                        async def _turn_warm(spk=speaker):
                            t0 = time.perf_counter()
                            tid, _ = last_turn_row()
                            res = await warm_after_turn(lambda: SCHED.run("warm", backend.warm(build_messages("Hello.", spk, warm_only=True, refresh=False)), quiet_s=1.5),
                                                        lambda: last_turn["at"], Preempted, gap_s=2.0)        # (the scheduler wants 1.5 s of quiet after the voice stops)
                            if res == "warmed":
                                keeper.done("after_turn", (time.perf_counter() - t0) * 1000, tid)
                                log.info("conversation re-read (after turn): %d ms", round((time.perf_counter() - t0) * 1000))
                        turn_warm_task["t"] = asyncio.get_event_loop().create_task(_turn_warm())
                    if check_voice and "you, owner" in reply.text.lower():   # he asked: the next "yes" teaches my ears
                        voice.update(check={"emb": cand["emb"], "at": time.time()}, asked_at=time.time(), candidate=None)
                    if ask and asked_in(reply.text, ask):   # he really asked it: wait for the owner's answer
                        curiosity.asked(ask)
                        if (gid := mem_gaps.gap_id(ask)) is not None:
                            learning.event(gid, "asked the owner", "echo")
                    st = getattr(backend, "last_stats", {})
                    log.info("turn ok expression=%s first_token_ms=%d prompt_tokens=%s prompt_ms=%s reply_tokens=%s "
                             "thinking_chars=%s tools=%s", reply.expression, round(((t_first or time.perf_counter()) - t_start) * 1000),
                             st.get("prompt_tokens"), st.get("prompt_ms"), st.get("reply_tokens"),
                             st.get("thinking_chars", 0), [c["name"] + (":ok" if c["ok"] else ":no") for c in turn.calls]
                             if turn else "-")   # content never logged
                    fid = trainer.record(text, reply.text, speaker, replay_of)   # testing on: logged for 👍/👎
                    await sock.send_json({"type": "reply", **reply.model_dump(), **({"fid": fid} if fid else {}),
                                          **({"replay_of": replay_of} if replay_of else {})})
                    # 2026-11-05 (the owner): when I talk about a photo, it goes on screen so he can see what I mean
                    try:
                        if (turn_photo and not gift and "vision_lean" not in rec.hints and "research_lean" not in rec.hints and not (time.time() - last_photo.get("shown", 0) < PHOTO_S
                                                and last_photo.get("shown_sha") == turn_photo)
                                and showphoto.reply_shows(reply.text, showphoto.description(store, turn_photo), asked_photo)
                                and photos.view_path(turn_photo + ".jpg").exists()):
                            last_photo.update(sha=turn_photo, at=time.time(), shown=time.time(), shown_sha=turn_photo)
                            await sock.send_json({"type": "photo", "url": f"/api/photos/view/{turn_photo}.jpg"})
                            rec.hints.append("photo_shown")
                        # the owner asked to see one ("show it to me") and my answer names it ("how about the photo of you and
                        # Daisy from January?"): show that one now instead of only offering it (2026-11-10)
                        elif "vision_lean" not in rec.hints and "research_lean" not in rec.hints and (showphoto.asks_to_show(text) or browser.is_yes(text) or re.search(r"\bshow\b", text, re.I)) \
                                and not showphoto._OWNER_SHOWS.search(text) and showphoto.PHOTO_TALK.search(reply.text) \
                                and (sha := showphoto.pick(reply.text, store, last_photo.get("sha"), tie_ok=True)) \
                                and photos.view_path(sha + ".jpg").exists():
                            last_photo.update(sha=sha, at=time.time(), shown=time.time(), shown_sha=sha)
                            await sock.send_json({"type": "photo", "url": f"/api/photos/view/{sha}.jpg"})
                            rec.hints.append("photo_shown")
                    except Exception as e:  # noqa: BLE001 (photo drive not connected: just talk)
                        log.warning("photo auto-show failed: %s", type(e).__name__)
                    # 2026-11-02: an offer or announcement in my reply ("would you like to go to The Weather Channel?",
                    # "I will open YouTube and play Do It Again") becomes real: kept for a "yes", or done now if I said I'm
                    # doing it right after they said yes. Only things browser/music can really open or play.
                    try:
                        if not not_done and (o := browser.offer_from_reply(reply.text, speaker, recent=recent_words + " " + text,
                                                                           last_play=last_play)):
                            o_act, claim = o
                            if claim and browser.is_yes(text):
                                said = await perform(o_act, speaker)
                                rec.hints.append("claim_done")
                                if said.startswith("I couldn't"):
                                    await sock.send_json({"type": "reply", "text": said, "expression": "neutral", "intensity": 0.0})
                            else:
                                pending_offer.update(act=o_act, at=time.time())
                                cstate.offer(o_act)
                                rec.hints.append("offer_kept")
                    except Exception as e:  # noqa: BLE001
                        log.warning("offer handling failed: %s", type(e).__name__)
                    await sock.send_json({"type": "state", "state": "idle"})
                    rec.llm_calls = st.get("rounds") or 1
                    rec.prompt_tokens, rec.reply_tokens = st.get("prompt_tokens"), st.get("reply_tokens")
                    rec.prompt_ms, rec.load_ms = st.get("prompt_ms"), st.get("load_ms")
                    rec.tools = [c["name"] + (":ok" if c["ok"] else ":no") for c in turn.calls] if turn else []
                    rec.skill_shadow = list(turn.shadow) if turn else []
                    ecw.publish("replied", next_action="tools" if turn else "reply",
                                active_context={"speaker": speaker or "typed", "route": "llm_tools" if turn else "llm"})
                    rec.ecw = ecw.snapshot()
                    rec.exec = xplan.as_record()
                    wiki_sent = False
                    if sky_state is not None:      # the cards went out as soon as the page was read; if there were none, NASA's pictures instead
                        wiki_sent = bool(sky_state.get("ok"))
                        if not wiki_sent:
                            wiki_sent = await nasa_pane(text, phone_user, sock, force=True)
                    if not phone_user and turn is not None and not doc_kind and tools.is_astronomy(text) and not tools.is_skywatch(text):      # skywatcher questions: the chart page has the NASA link under it
                        try:
                            if (nasa_url := nasa_page_for_mac(turn)):
                                await asyncio.to_thread(browser.run, browser.Action(say="", url=nasa_url))
                        except Exception as e:  # noqa: BLE001
                            log.info("nasa page not opened: %s", type(e).__name__)
                    if nasa_task is not None:
                        try:
                            wiki_sent = wiki_sent or (bool(await asyncio.wait_for(nasa_task, 15)) and bool(phone_user))     # the tablet's pane is already NASA's
                        except Exception:  # noqa: BLE001
                            pass
                    if phone_user and side_window_question(text) and not noaa.is_weather_ask(text) and not (turn is not None and turn.pages and (
                            tools.is_menu(text) or tools.is_poem(text) or tools.is_lookup(text) or tools.is_events(text) or tools.is_astronomy(text))):
                        try:   # 2026-11-11 (the owner): a question gets a Wikipedia pane: picture, summary, link
                            q = re.sub(r"^(?:(?:hey |ok )?echo,?\s+)?(?:who|what|when|where|which|how \w+)\s+(?:is|are|was|were|did|does|do)\s+(?:the\s+)?", "", text.strip(), flags=re.I).strip(" ?.!")
                            wiki = await asyncio.to_thread(imagesearch.lookup, q or text, 4)
                            if wiki and wiki[0].get("snippet"):
                                await sock.send_json({"type": "panel", "kind": "images", "title": wiki[0]["title"], "items": wiki})
                                wiki_sent = True
                        except Exception as e:  # noqa: BLE001
                            log.info("wikipedia pane skipped: %s", type(e).__name__)
                    if wiki_sent:
                        pass
                    elif phone_user and turn is not None and turn.pages:
                        # 2026-11-11 (the owner): all the relevant information goes in the information pane, not only the spoken part
                        pg = turn.pages[-1]
                        more = [{"title": x["title"][:120], "url": x["url"]} for x in turn.pages[:-1]] + [
                            {"title": h.title[:120], "url": h.url} for h in (getattr(turn, "hits", None) or [])[:5]
                            if h.url != pg["url"]]
                        await sock.send_json({"type": "panel", "kind": "text", "title": pg["title"][:120], "url": pg["url"],
                                              "text": pg["text"][:6500], "items": more[:6]})
                    elif phone_user and turn is not None and getattr(turn, "hits", None):
                        try:   # the phone's side window: the websites this answer came from
                            await sock.send_json({"type": "panel", "kind": "web", "title": "Where this came from",
                                                  "items": [{"title": h.title[:120], "url": h.url, "snippet": h.snippet[:240]}
                                                            for h in turn.hits[:6]]})
                        except Exception:  # noqa: BLE001
                            pass
                    elif phone_user and side_window_question(text):
                        try:   # answered without looking anything up: earlier sources on this, or a quick search
                            items = recent_sources(text, store.recent_turns(12))
                            title = "Where this came from"
                            if not items:
                                from core import search as web_search
                                hits = await asyncio.to_thread(web_search.search, text, 5)
                                items = [{"title": h.title[:120], "url": h.url, "snippet": h.snippet[:240]} for h in hits]
                                title = "More about this"
                            if items:
                                await sock.send_json({"type": "panel", "kind": "web", "title": title, "items": items[:6]})
                        except Exception as e:  # noqa: BLE001
                            log.info("side window skipped: %s", type(e).__name__)
                    try:   # Stage 5a: a question I couldn't answer → a proposed learning objective (recorded only)
                        if (gk := mem_gaps.detect(rec.plan.get("kind"), rec.grounding.get("label"), reply.text, text)):
                            learning.note(gk, text, speaker)
                            rec.hints.append("gap_" + gk)
                    except Exception as e:  # noqa: BLE001
                        log.warning("gap not recorded: %s", type(e).__name__)
                    done(rec, "llm_tools" if turn else "llm", speaker)
                except asyncio.CancelledError:
                    if not busy.pop("stopped", False):
                        raise
                    me.uncancel()
                    forgot = store.drop_unanswered()
                    log.info("stopped by the user: work cancelled, question forgotten=%s", forgot)
                    try:
                        await sock.send_json({"type": "stopped"})
                        await sock.send_json({"type": "state", "state": "idle"})
                    except Exception:  # noqa: BLE001
                        pass
                    continue
        except WebSocketDisconnect:
            pass
        finally:
            try:
                reader_task.cancel()
            except NameError:
                pass
            dds.leave()   # window closed mid-daydream: stop the work
            if sock in windows:
                windows.remove(sock)
            for lst in phone_socks.values():
                if sock in lst:
                    lst.remove(sock)

    def phone_address():   # what the loved one types into the phone app: this Mac's private Tailscale name
        try:
            out = subprocess.run(["/opt/homebrew/bin/tailscale", f"--socket={ROOT}/data/tailscale/tailscaled.sock", "status",
                                  "--json"], capture_output=True, text=True, timeout=5).stdout
            me = json.loads(out).get("Self", {})
            name = (me.get("DNSName") or "").rstrip(".")
            return {"https": f"https://{name}" if name else None, "ip": (me.get("TailscaleIPs") or [None])[0],
                    "online": bool(me.get("Online"))}
        except Exception:
            return None

    from teacher.api import router as teacher_router   # the loved one's document helper (student codes only leave the Mac)
    app.include_router(teacher_router(ROOT / "data" / "teacher", helper, cfg.llm.host, cfg.llm.model, log,
                                      ROOT / "config" / "teacher.json", ROOT / "config" / "google-client.json",
                                      stt, phone_address))

    @app.middleware("http")
    async def fresh_pages(request: Request, call_next):
        """Pages always check for a newer copy, so a reload after an update never runs old code."""
        resp = await call_next(request)
        if resp.headers.get("content-type", "").startswith("text/html"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    app.state.build_messages, app.state.reread = build_messages, reread   # for tests (Phase 7: warm prompt = next prefix)
    app.mount("/", StaticFiles(directory=ROOT / "renderer", html=True), name="ui")
    return app


def main() -> None:
    import uvicorn
    cfg = load_config()
    setup_logging(cfg)
    log.info("starting on %s:%s", cfg.server.host, cfg.server.port)
    uvicorn.run(create_app(cfg), host=cfg.server.host, port=cfg.server.port)


if __name__ == "__main__":
    main()
