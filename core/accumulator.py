"""Echo Accumulator (the Avatar Collector as a NewTricks plugin; the owner 2026-11-25). Onboarding a person Echo will echo.

Parts: Voice Trainer first (the Avatar Collector's read-aloud sentences), then the Face Trainer, then Echo Interview (Echo interviews the subject), Story
Time (the 35 life-memory questions, by age) and Talk About (Echo asks family and friends about the subject). Interviews are SPOKEN conversations through
Echo's own microphone and voice; voice and face training use the existing Avatar Collector recorder (voice/studio.py, the phone Collector app).

Two separate vaults per subject:
  * face and voice vault: <dataset_root>/subjects/<slug>/  (the original user's own vault is the dataset root itself, as it always was)
  * interviews and stories vault: data/accumulator/<slug>/interviews/ (transcripts, who said what, when). Never fed into Echo's memory automatically.

THE ONBOARDING RULE: this plugin never changes the ORIGINAL user's voice, face or preferences silently. Any action that would add to, redo or delete the
original's data raises NeedsAck (a warning the person must acknowledge), the files that were there are listed first (a snapshot, so a change can be
seen and undone), the acknowledgement is written to a log, and the original's files are never overwritten or deleted by this module. Nothing here applies
anything to Echo's live voice, face or personality.

Rules only: no model call (the server may ask the model for a follow-up question), no network.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "accumulator"
BANK = Path(__file__).resolve().parent / "accumulator_data"
ORIGINAL = "owner"                       # the original Echo's person: the Avatar Collector dataset has always been his
IDLE_S = 30 * 60                         # an interview left alone this long is closed
VOICE_REQUIRED_DEFAULT = 72              # the Avatar Collector's read-aloud sentences: all of them, voice first

WARNING = {
    "title": "This is the original Echo",
    "text": ("{name} is the person Echo is today. Adding, redoing or deleting voice takes or face recordings here changes the data Echo's voice and face are "
             "built from, and interview answers can change what Echo believes and says about {name}. Nothing is applied to Echo automatically, new files are "
             "only added next to the originals (never overwritten or deleted), and a list of what was there is saved first. Go on only if you mean to."),
    "ok": "I understand, add to the original", "cancel": "Cancel, keep the original as it is",
}
BANNER = "Onboarding: new people are kept in their own vaults. Nothing here changes Echo's own voice, face or preferences."


class NeedsAck(Exception):
    """An action that would change the original user's data was asked for without the person acknowledging the warning."""
    def __init__(self, subject: dict, action: str):
        super().__init__("acknowledgement needed")
        self.warning = dict(WARNING, text=WARNING["text"].format(name=subject["name"]), action=action, subject=subject["slug"])


class AccError(Exception):
    pass


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:30]
    if not s or s in ("subjects", "audit", "original"):
        raise AccError("That name can't be used.")
    return s


# ---- question banks ------------------------------------------------------------------------------------------------------------------------
INTERVIEW = {   # Echo interviews the subject, in their own words (topics are the chips on the Echo Interview screen)
    "about_me": ("About me", ["Tell me about yourself the way you would to someone you just met.", "What three words would the people who love you use to describe you?",
                              "What are you proud of that most people don't know about?", "What do you do first thing when you wake up?",
                              "What makes you laugh out loud?", "What is something you believe that you used to think was silly?"]),
    "work": ("Work and hands", ["What do you do for work, and how did you end up doing it?", "What is the hardest day at work you can remember, and how did you get through it?",
                                "What is something you know how to do that you wish more people did?", "Who taught you the most about doing a job well?",
                                "When something breaks, what do you do?", "What would you do all day if money didn't matter?"]),
    "values": ("What matters", ["What is the most important thing you have learned about life?", "What do you want your family to always remember you stood for?",
                                "When you disagree with someone you love, what do you do?", "What does a good day look like for you?",
                                "What do you owe people, and what do they owe you?", "What advice would you give your younger self?"]),
    "humor": ("Humor", ["What is the funniest thing that ever happened to you?", "Who in your life makes you laugh the most, and why?",
                        "What is a joke or saying you tell all the time?", "What do you do when you are nervous?", "What is something silly you are secretly good at?"]),
    "people": ("People", ["Tell me about the people closest to you and what each one means to you.", "Who do you call when something good happens? When something bad happens?",
                          "What is your favorite thing to do with your family?", "How do you show someone you care about them?",
                          "Who has influenced you most, and how?", "What do you wish you had said to someone, or said more often?"]),
    "daily_life": ("Everyday life", ["Walk me through an ordinary day, start to finish.", "What is your favorite meal, and who makes it best?", "What music or sounds do you turn on without thinking?",
                                     "Where do you go when you need to think?", "What is a small ritual you would miss if it stopped?", "How do you like to spend a quiet evening?"]),
    "beliefs": ("Beliefs and hopes", ["What do you believe happens after we are gone?", "What gives you hope when things look bad?", "What are you most afraid of, and what do you do about it?",
                                      "What do you hope people say about you someday?", "What is one thing you would still like to do?"]),
}
ABOUT = [   # Echo asks family and friends about the subject; {name} is the subject. Names only (no he/she), so nothing is guessed about anyone.
    "How do you know {name}, and how long have you known each other?", "What is {name} like when things get hard?", "What is something {name} always says or does that makes you smile?",
    "What is {name} like first thing in the morning?", "What is {name} really good at that other people might not notice?", "Tell me about a time {name} surprised you.",
    "What does {name} care about most?", "How does {name} act when {name} is angry or upset?", "What is {name} like when {name} is happy?", "What is your favorite memory with {name}?",
    "What is something {name} taught you?", "How does {name} usually say goodbye or thank you?", "What would {name} do in an emergency?", "What does {name} do when someone needs help?",
    "What is {name}'s sense of humor like? Can you give me an example?", "What is something {name} is stubborn about?", "What words or phrases do you hear {name} use all the time?",
    "What is {name} like with children, or with animals?", "What do you think {name} is proudest of?", "What do you hope people remember about {name}?",
]
STORY_PERIODS = [("childhood", "Childhood"), ("teen", "Teenage years"), ("young_adult", "Young adult"), ("adult", "Grown-up life"), ("recent", "These days"), ("unknown", "Any memory")]
ACKS = ["Thank you.", "I see.", "That's good to know.", "Thanks for telling me that.", "Mm-hm.", "I'm glad you shared that."]
YES = re.compile(r"^\W*(?:yes|yeah|yep|yup|sure|okay|ok|of course|that'?s (?:fine|okay|ok)|i (?:do|agree|consent)|go ahead|fine)\b", re.I)
NO = re.compile(r"^\W*(?:no|nope|nah|i (?:don'?t|do not)|not (?:now|really|today)|i'?d rather not)\b", re.I)
DONE_WORDS = re.compile(r"\b(?:that'?s (?:all|enough|it)|i'?m done|let'?s stop|no more questions)\b", re.I)


def story_questions() -> list[dict]:
    return json.loads((BANK / "story_questions.json").read_text())


# ---- commands (typed or spoken to Echo) ------------------------------------------------------------------------------------------------------
_W = r"[A-Za-z][A-Za-z' .-]{0,38}?"
CMD = [
    ("stop", re.compile(r"^\W*(?:please )?(?:stop|end|finish|pause|cancel)\s+(?:the\s+)?(?:echo\s+)?(?:interview|story\s*time|talk(?:ing)? about\b.*)\W*$|^\W*that'?s enough for (?:the )?interview\W*$", re.I)),
    ("story", re.compile(r"^\W*(?:please )?(?:start|begin|resume|do)\s+(?:the\s+)?(?:echo\s+)?story\s*time(?:\s+(?:for|with|of)\s+(?P<who>" + _W + r"))?\W*$", re.I)),
    ("about", re.compile(r"^\W*(?:please )?(?:start|begin)?\s*talk(?:ing)?\s+about\s+(?P<subj>" + _W + r")\s+with\s+(?P<resp>" + _W + r")(?:\s*\((?P<rel>[^)]{1,30})\))?\W*$", re.I)),
    ("interview", re.compile(r"^\W*(?:please )?(?:start|begin|resume|do)\s+(?:the\s+)?(?:echo\s+)?interview(?:\s+(?:for|with|of)\s+(?P<who>" + _W + r"))?\W*$", re.I)),
    ("skipvoice", re.compile(r"^\W*(?:please )?go on without (?:the )?voice training(?:\s+(?:for|with|of)\s+(?P<who>" + _W + r"))?\W*$", re.I)),
    ("trainer", re.compile(r"^\W*(?:please )?(?:open|start|begin|do)\s+(?:the\s+)?(?:echo\s+)?(?P<which>voice|face)\s+trainer(?:\s+(?:for|with|of)\s+(?P<who>" + _W + r"))?\W*$", re.I)),
    ("add", re.compile(r"^\W*(?:please )?add\s+(?:a\s+)?(?:new\s+)?subject\s+(?:named\s+|called\s+)?(?P<name>" + _W + r")(?:\s*[,(]\s*(?:my\s+|the\s+)?(?P<rel>[A-Za-z ]{2,30})\)?)?\W*$", re.I)),
]


def parse(text: str) -> dict | None:
    t = (text or "").strip()
    if not t or len(t) > 160:
        return None
    for kind, rx in CMD:
        m = rx.match(t)
        if m:
            return dict(kind=kind, **{k: (v or "").strip() for k, v in m.groupdict().items()})
    return None


class Accumulator:
    def __init__(self, dataset_root: Path, data_dir: Path | None = None, clock=time.time, studio_factory=None):
        self.dataset_root = Path(dataset_root)
        self.dir = Path(data_dir) if data_dir else DATA
        self.now = clock
        self.studio_factory = studio_factory          # slug-vault Path -> object with .stats() / .consent() (voice.studio.Studio)
        self.active: dict | None = None
        self.voice_required = VOICE_REQUIRED_DEFAULT

    # ---- subjects -----------------------------------------------------------------------------------------------------------------------
    @property
    def _file(self) -> Path:
        return self.dir / "subjects.json"

    def _load(self) -> list[dict]:
        try:
            rows = json.loads(self._file.read_text())
        except (OSError, ValueError):
            rows = []
        if not any(r.get("slug") == ORIGINAL for r in rows):
            rows.insert(0, {"slug": ORIGINAL, "name": "the owner", "relationship": "the original Echo", "original": True, "added": self.now()})
        return rows

    def _save(self, rows: list[dict]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, indent=1))
        tmp.replace(self._file)

    def subjects(self) -> list[dict]:
        return self._load()

    def get(self, ref: str) -> dict:
        ref = (ref or "").strip().lower()
        rows = self._load()
        hit = next((r for r in rows if r["slug"] == ref or r["name"].lower() == ref or r["name"].lower().split(" ")[0] == ref), None)
        if not hit:
            raise AccError(f"I don't have a subject called {ref or 'that'}.")
        return hit

    def add_subject(self, name: str, relationship: str = "") -> dict:
        name = re.sub(r"\s+", " ", (name or "").strip())[:40]
        slug = slugify(name)
        rows = self._load()
        if any(r["slug"] == slug for r in rows):
            raise AccError(f"{name} is already a subject.")
        rec = {"slug": slug, "name": name, "relationship": (relationship or "").strip()[:30], "original": False, "added": self.now()}
        rows.append(rec)
        self._save(rows)
        self.vault_root(slug).mkdir(parents=True, exist_ok=True)          # the face and voice vault: its own folder
        (self.interviews_dir(slug)).mkdir(parents=True, exist_ok=True)    # the interviews vault: a different place
        return rec

    # ---- the two vaults ---------------------------------------------------------------------------------------------------------------
    def vault_root(self, slug: str) -> Path:
        """Face and voice vault. The original user's is the Avatar Collector's dataset root itself; everyone else has a folder of their own."""
        return self.dataset_root if slug == ORIGINAL else self.dataset_root / "subjects" / slugify(slug)

    def interviews_dir(self, slug: str) -> Path:
        return self.dir / slugify(slug) / "interviews"

    # ---- the onboarding warning for the original user -----------------------------------------------------------------------------------
    def guard(self, slug: str, action: str, ack: bool = False, who: str = "") -> dict:
        """Call before anything that would add to, redo or delete a subject's face/voice/interview data. For the ORIGINAL user this needs the warning
        acknowledged: without `ack` it raises NeedsAck; with it, what is there is listed (snapshot) and the acknowledgement is logged."""
        s = self.get(slug)
        if not s.get("original"):
            return {"original": False}
        if not ack:
            raise NeedsAck(s, action)
        snap = self._snapshot(s["slug"])
        self._audit({"at": self.now(), "action": action, "subject": s["slug"], "by": who or "unknown", "snapshot": snap})
        return {"original": True, "snapshot": snap}

    def _snapshot(self, slug: str) -> str:
        """A list of the original's files (name, size) saved before a change, so it can be seen and undone. Returns the file name."""
        root = self.vault_root(slug)
        rows = []
        if root.is_dir():
            for sub in ("raw", "consent"):
                base = root / sub
                if base.is_dir():
                    rows += [[str(p.relative_to(root)), p.stat().st_size] for p in sorted(base.rglob("*")) if p.is_file()][:20000]
        name = time.strftime("snapshot-%Y%m%d-%H%M%S.json", time.localtime(self.now()))
        d = self.dir / "snapshots"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(json.dumps({"subject": slug, "files": rows}))
        return name

    def _audit(self, rec: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / "audit.jsonl").open("a") as f:
            f.write(json.dumps(rec) + "\n")

    def audit(self, n: int = 20) -> list[dict]:
        try:
            return [json.loads(x) for x in (self.dir / "audit.jsonl").read_text().splitlines()[-n:]]
        except OSError:
            return []

    def delete_subject(self, slug: str, ack: bool = False, who: str = "") -> dict:
        """Remove a subject. The original user can never be removed here; for anyone else the interviews vault and the face/voice vault go."""
        s = self.get(slug)
        if s.get("original"):
            raise AccError("The original Echo's person can't be removed from here.")
        import shutil
        shutil.rmtree(self.interviews_dir(s["slug"]).parent, ignore_errors=True)
        shutil.rmtree(self.vault_root(s["slug"]), ignore_errors=True)
        self._save([r for r in self._load() if r["slug"] != s["slug"]])
        self._audit({"at": self.now(), "action": "delete_subject", "subject": s["slug"], "by": who or "unknown"})
        return {"deleted": s["slug"]}

    # ---- progress ---------------------------------------------------------------------------------------------------------------------------
    def _answers(self, slug: str) -> list[dict]:
        out = []
        d = self.interviews_dir(slug)
        if d.is_dir():
            for f in sorted(d.glob("*.jsonl")):
                for line in f.read_text().splitlines():
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
        return out

    def progress(self, slug: str) -> dict:
        s = self.get(slug)
        vault = self.vault_root(s["slug"])
        voice = {"kept": 0, "total": self.voice_required, "minutes": 0.0}
        consent = None
        if self.studio_factory and vault.is_dir():
            try:
                st = self.studio_factory(vault)
                stats = st.stats()
                voice.update(kept=min(len(stats.get("kept_prompt_ids", [])), self.voice_required), minutes=stats.get("kept_minutes", 0.0))
                consent = st.consent()
            except Exception:  # noqa: BLE001  (the drive may be unplugged: progress shows nothing rather than failing)
                pass
        voice["done"] = voice["kept"] >= voice["total"]
        face = {"sessions": 0, "tasks": 0}
        raw = vault / "raw" / "phone"
        if raw.is_dir():
            for sess in raw.iterdir():
                n = sum(1 for p in sess.glob("take-*.json") if re.search(r'"task_kind":\s*"(?:face|photo)"', p.read_text()[:2000]))
                if n:
                    face["sessions"] += 1
                    face["tasks"] += n
        face["done"] = face["tasks"] >= 20
        ans = self._answers(s["slug"])
        by_mode = lambda m: [a for a in ans if a.get("mode") == m and a.get("qid") != "consent"]    # noqa: E731  (the recorded yes is not an answer)
        story = by_mode("story")
        people: dict[str, dict] = {}
        for a in by_mode("about"):
            p = people.setdefault(a.get("respondent", "?"), {"name": a.get("respondent", "?"), "relationship": a.get("relationship", ""), "answers": 0})
            p["answers"] += 1
        unlocked = {"voice": True, "face": voice["done"] or bool(s.get("voice_skipped")), "interview": voice["done"] or bool(s.get("voice_skipped")),
                    "story": voice["done"] or bool(s.get("voice_skipped")), "about": voice["done"] or bool(s.get("voice_skipped"))}
        return {"subject": s, "consent": bool(consent), "consent_name": (consent or {}).get("name"), "voice": voice, "face": face,
                "interview": {"answers": len(by_mode("interview")), "topics": sorted({a.get("topic") for a in by_mode("interview") if a.get("topic")})},
                "story": {"told": len(story), "periods": sorted({a.get("topic") for a in story if a.get("topic")}), "total": len(story_questions())},
                "about": {"people": list(people.values()), "answers": sum(p["answers"] for p in people.values())},
                "unlocked": unlocked, "banner": BANNER, "original": bool(s.get("original"))}

    def skip_voice_first(self, slug: str, ack: bool = False, who: str = "") -> dict:
        """The person chooses to go on before the voice is done (the lock is a default, not a wall). Logged."""
        s = self.get(slug)
        rows = self._load()
        for r in rows:
            if r["slug"] == s["slug"]:
                r["voice_skipped"] = True
        self._save(rows)
        self._audit({"at": self.now(), "action": "skip_voice_first", "subject": s["slug"], "by": who or "unknown"})
        return {"ok": True}

    def snapshot(self) -> dict:
        """What the plugin's screens read (read-only): the subjects with progress, the interview in progress, the last answers."""
        subs = []
        for s in self._load():
            try:
                subs.append(self.progress(s["slug"]))
            except Exception:  # noqa: BLE001
                subs.append({"subject": s, "error": True})
        act = None
        if self.active:
            a = self.active
            act = {k: a[k] for k in ("subject", "mode", "topic", "respondent", "relationship", "stage", "question", "count", "started")}
            act["recent"] = a.get("recent", [])[-4:]
        return {"subjects": subs, "active": act, "banner": BANNER, "warning": WARNING, "audit": self.audit(5),
                "topics": [{"id": k, "label": v[0]} for k, v in INTERVIEW.items()], "periods": [{"id": k, "label": v} for k, v in STORY_PERIODS]}

    # ---- the interview conversation ----------------------------------------------------------------------------------------------------
    def _asked(self, slug: str, mode: str, who: str = "") -> set[str]:
        return {a.get("qid") for a in self._answers(slug) if a.get("mode") == mode and (not who or a.get("respondent") == who)}

    def _pick(self, slug: str, mode: str, topic: str, who: str = "") -> tuple[str, str, str] | None:
        """(question id, question text, topic) not yet asked in this mode/topic/person, or None when the bank is finished."""
        done = self._asked(slug, mode, who)
        sub = self.get(slug)["name"]
        if mode == "interview":
            topics = [topic] if topic in INTERVIEW else list(INTERVIEW)
            for tp in topics:
                for i, q in enumerate(INTERVIEW[tp][1]):
                    if f"{tp}-{i}" not in done:
                        return f"{tp}-{i}", q, tp
        elif mode == "story":
            qs = story_questions()
            order = [p for p, _ in STORY_PERIODS]
            qs.sort(key=lambda x: (x["id"] in done, order.index(x["period"]) if x["period"] in order else 9))
            for q in qs:
                if q["id"] not in done and (not topic or q["period"] == topic):
                    return q["id"], q["text"], q["period"]
        elif mode == "about":
            for i, q in enumerate(ABOUT):
                if f"about-{i}" not in done:
                    return f"about-{i}", q.format(name=sub), "about"
        return None

    def start(self, mode: str, subject: str, topic: str = "", respondent: str = "", relationship: str = "", ack: bool = False, who: str = "") -> str:
        """Begin an interview; returns what Echo says first. The consent question comes first, every time."""
        if mode not in ("interview", "story", "about"):
            raise AccError("I don't know that kind of interview.")
        s = self.get(subject)
        if not self.progress(s["slug"])["unlocked"]["interview" if mode == "interview" else mode]:
            raise AccError(f"Voice training comes first for {s['name']}: {self.voice_required} sentences. You can choose to go on anyway.")
        self.guard(s["slug"], f"{mode}_interview", ack, who)             # the original: warning first
        sub = s["name"]
        who_name = respondent or (sub if mode != "about" else "")
        if mode == "about" and not who_name:
            raise AccError(f"Who is Echo talking to about {sub}?")
        self.active = {"subject": s["slug"], "subject_name": sub, "mode": mode, "topic": topic, "respondent": who_name, "relationship": relationship, "stage": "consent",
                       "question": "", "qid": "", "count": 0, "started": self.now(), "last": self.now(), "recent": []}
        if mode == "about":
            return (f"Hello {who_name}. I'm helping build an Echo of {sub}, and I'd like to ask you a few questions about {sub}. I'll record what you say as text, "
                    f"and keep it with your name. Is that okay with you?")
        return (f"Before we start: I'll record what you say as text, kept with your name, to help build an Echo of {sub}. You can say stop at any time. "
                f"Is that okay?")

    def answer(self, text: str, speaker: str | None = None, heard_how: str = "typed") -> dict | None:
        """The next thing the person said. None if no interview is running. Returns {"say": ..., "done": bool, "followup_for": (question, answer) | None}."""
        a = self.active
        if not a:
            return None
        if self.now() - a["last"] > IDLE_S:
            self.active = None
            return None
        a["last"] = self.now()
        t = (text or "").strip()
        if a["stage"] == "consent":
            if NO.match(t):
                self.active = None
                return {"say": "No problem. Nothing was recorded. Thank you.", "done": True}
            if YES.match(t):
                a["stage"] = "asking"
                self._log(a, "consent", "Do you agree to be recorded as text?", t, speaker, heard_how)
                return self._next(a, lead="Thank you.")
            return {"say": "Sorry, I need a clear yes or no. Is it okay if I record your answers as text?", "done": False}
        if DONE_WORDS.search(t):
            self.active = None
            return {"say": f"All right. Thank you, {a['respondent'] or 'that was lovely'}. We can pick this up again any time.", "done": True}
        if a["stage"] == "asking" and a["question"]:
            self._log(a, a["qid"], a["question"], t, speaker, heard_how)
            a["count"] += 1
            a["recent"].append({"q": a["question"], "a": t[:300]})
            return self._next(a, lead=ACKS[a["count"] % len(ACKS)], followup=(a["question"], t))
        return None

    def _next(self, a: dict, lead: str = "", followup: tuple[str, str] | None = None) -> dict:
        nxt = self._pick(a["subject"], a["mode"], a["topic"], a["respondent"] if a["mode"] == "about" else "")
        if not nxt:
            self.active = None
            return {"say": f"{lead} That's every question I have for now. Thank you so much.".strip(), "done": True}
        a["qid"], a["question"], tp = nxt
        a["topic"] = a["topic"] or ""
        a["cur_topic"] = tp
        return {"say": f"{lead} {a['question']}".strip(), "done": False, "followup_for": followup, "next_question": a["question"], "lead": lead}

    def use_followup(self, q: str) -> None:
        """The server asked the model for a follow-up question: Echo says it instead of the next bank question (the bank one is asked after)."""
        if self.active:
            self.active["question"] = q
            self.active["qid"] = f"follow-{int(self.now())}"

    def _log(self, a: dict, qid: str, question: str, answer: str, speaker: str | None, heard_how: str) -> None:
        d = self.interviews_dir(a["subject"])
        d.mkdir(parents=True, exist_ok=True)
        rec = {"at": self.now(), "when": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.now())), "mode": a["mode"], "topic": a.get("cur_topic") or a.get("topic", ""),
               "qid": qid, "question": question, "answer": answer[:4000], "respondent": a["respondent"], "relationship": a.get("relationship", ""),
               "speaker": speaker or "", "heard_how": heard_how, "consent": True}
        with (d / f"{time.strftime('%Y%m%d', time.localtime(self.now()))}.jsonl").open("a") as f:
            f.write(json.dumps(rec) + "\n")
        os.chmod(d / f"{time.strftime('%Y%m%d', time.localtime(self.now()))}.jsonl", 0o600)

    def stop(self, why: str = "") -> bool:
        was = self.active is not None
        self.active = None
        return was

    # ---- commands ---------------------------------------------------------------------------------------------------------------------------
    def handle_command(self, cmd: dict, speaker: str | None = None, ack: bool = False) -> str:
        """Run a parsed command and return what Echo says. Raises NeedsAck for the original's data (the server turns that into the warning)."""
        k = cmd["kind"]
        if k == "stop":
            return "Okay, I've stopped the interview. Everything so far is saved." if self.stop() else "There's no interview running."
        if k == "add":
            s = self.add_subject(cmd["name"], cmd.get("rel", ""))
            return (f"I've added {s['name']} as a subject. Their voice and face will be kept in a vault of their own. "
                    f"The first step is the Voice Trainer in the Echo Accumulator plugin, and {s['name']} gives their own consent there.")
        if k == "skipvoice":
            s = self.get(cmd.get("who") or ORIGINAL)
            self.skip_voice_first(s["slug"], who=speaker or "")
            return f"All right. {s['name']} can go on before the voice training is finished. It's still the best first step."
        if k == "interview":
            return self.start("interview", cmd.get("who") or ORIGINAL, ack=ack, who=speaker or "")
        if k == "story":
            return self.start("story", cmd.get("who") or ORIGINAL, ack=ack, who=speaker or "")
        if k == "about":
            return self.start("about", cmd["subj"], respondent=cmd["resp"], relationship=cmd.get("rel", ""), ack=ack, who=speaker or "")
        raise AccError("I didn't understand that.")
