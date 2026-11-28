"""Goals that last (Evolution item 4): what Echo is still waiting to hear, and what someone is in the middle of.

Memories say what happened; a goal says what is still open. Two kinds for now:
  waiting  "my test results come back tomorrow"      → later: "how did the results come out?"
  project  "I'm sanding the fence boards"            → later: "how's the fence coming? one idea: …"

Rules only (patterns on what the person said), no model call, no network. A goal is the person's own short phrase (80
characters at most), who said it, when, and when it is due. Nothing is stored that was not said. Goals close when the person
says they're done, and are dropped after RETENTION_DAYS untouched. Everything is visible and deletable on the "What I'm keeping
in mind" page (renderer/goals.html, /api/goals).

Each open goal posts a bid into Awareness (core/awareness.py, "bookkeeping built on ideas from neuroscience; it does not claim
or imply experience"). The one consumer is `note()`: at most ONE line per quiet pause, once per goal per day, only when EDIM's
hold rules allow Echo to ask something of his own (core/edim_link.py curiosity_ok). The line is a one-time note on the message
(stripped from history afterwards), never part of the standing prompt, so the model's cache is untouched.
Advisory: a failure here never breaks a turn.
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from core.awareness import Bid

RETENTION_DAYS = 30
PHRASE_MAX = 80
MAX_OPEN = 40
PROMPT_GAP_S = 24 * 3600        # the same goal is raised at most once a day
SESSION_GAP_S = 2 * 3600        # and at most one goal every two hours, whoever it is about
MIN_AGE_S = 30 * 60             # not about something said just now
PROJECT_QUIET_S = 20 * 3600     # a project is asked about after it has been quiet most of a day
WAIT_LATER_S = 6 * 3600         # a waiting goal with no date is asked about after six hours
DAY = 24 * 3600

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_STOP = set("""a an the and or but so if of to in on at for with from by about as is are was were be been being am i me my mine we
our us you your it its this that these those there here then than too very just really also still yet already not no yes do does
did done have has had will would can could should shall may might going gonna get got getting like some any all one up out over
off down into onto again more most much many what when where who why how which while after before during today tomorrow tonight
later soon week morning afternoon evening weekend today's think thing things stuff""".split())

_EVENT = (r"(?:test|tests|results?|test results|lab results|appointment|interview|biopsy|scan|x-?ray|mri|surgery|exam|"
          r"check-?up|visit|delivery|package|call|callback|meeting|flight|trip|decision|answer|offer|letter|report|inspection|"
          r"estimate|quote|diagnosis|vet|dentist|doctor|court date|closing|bill|refund|insurance|claim|repair)")
_WHEN = (r"(?:tomorrow|tonight|today|this (?:morning|afternoon|evening|weekend)|next (?:week|month|monday|tuesday|wednesday|"
         r"thursday|friday|saturday|sunday)|on (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|later|soon|"
         r"in (?:a|an|\d+|two|three|four|five) (?:hour|hours|day|days|week|weeks))")
_WAITING = [
    re.compile(rf"\b(?:my|our|the|a)\s+(?:\w+\s+){{0,2}}{_EVENT}\b[^.!?]{{0,60}}\b{_WHEN}\b", re.I),
    re.compile(rf"\b{_WHEN}\b[^.!?]{{0,60}}\b(?:my|our|the)\s+(?:\w+\s+){{0,2}}{_EVENT}\b", re.I),
    re.compile(r"\b(?:i'?m|we'?re|i am|we are)\s+waiting\s+(?:to hear|for|on)\b", re.I),
    re.compile(r"\b(?:i|we)(?:'ll| will)\s+(?:find out|hear back|know|hear)\b[^.!?]{0,40}\b(?:tomorrow|later|soon|next|on|in)\b", re.I),
]
_PROJECT = re.compile(
    r"\b(?:i'?m|i am|we'?re|we are|i'?ve been|we'?ve been)\s+(?:going to\s+|about to\s+|trying to\s+|starting to\s+|"
    r"still\s+|in the middle of\s+)?(?:working on|fixing|building|painting|planting|sanding|repairing|cleaning|making|planning|"
    r"starting|rebuilding|installing|replacing|organi[sz]ing|renovating|remodeling|refinishing|restoring|writing|learning|"
    r"restoring|clearing|staining|sorting|packing)\b[^.!?]{2,70}"
    r"|\b(?:i|we)\s+(?:want|need|plan|hope|have|ought)\s+to\s+(?:paint|fix|build|repair|plant|sand|clean|replace|install|finish|"
    r"organi[sz]e|renovate|restore|write|learn|clear|stain|sort|pack)\b[^.!?]{2,70}", re.I)
_CLOSE = re.compile(
    r"\b(?:finally\s+)?(?:finished|completed|done with)\b|\b(?:that|it|this)\s+(?:fixed|solved|worked|did it)\b|\b(?:i'?m|we'?re|i am|we are|it'?s|it is|all|i'?ve|we'?ve)\s+"
    r"(?:finished|done|all done|through)\b|\b(?:finished|completed|got|received|heard|have)\s+(?:the|my|our)\s+"
    r"(?:\w+\s+){0,2}(?:results?|answer|call|letter|decision|report|package|delivery|news|fence|project)\b|"
    r"\b(?:came back|came in|arrived|went well|went fine|turned out|is done|are done|was done|were done)\b|"
    r"\b(?:gave up|forget about|never mind|dropped (?:it|the)|not doing|called off|cancel+ed)\b", re.I)
_NEGATED = re.compile(r"\b(?:not|never|no longer|don'?t|didn'?t|won'?t|wasn'?t|haven'?t|hasn'?t|hadn'?t|isn'?t|aren'?t|can'?t|couldn'?t|wouldn'?t|yet to)\b", re.I)
_HYPO = re.compile(r"\b(?:if|maybe|might|someday|one day|what if|wish|wonder)\b", re.I)
_QUESTION = re.compile(r"^\s*(?:what|when|where|who|why|how|which|is|are|do|does|did|can|could|would|should|will)\b", re.I)


_CLAUDE_TAG = re.compile(r"^\s*\(\s*this is claude\b", re.I)   # the chat relay's tag for Claude's own turns (workouts, tests)


def from_claude(text: str | None) -> bool:
    """Claude's workout/test turns are not the family's life: they neither add goals nor use up a goal's once-a-day ask."""
    return bool(_CLAUDE_TAG.match(text or ""))


def _clip(s: str, n: int = PHRASE_MAX) -> str:
    s = re.sub(r"\s+", " ", s).strip(" ,;:-—\"'")
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


def keys(text: str) -> set[str]:
    """Meaningful words of a phrase, lightly stemmed, for matching a later message to a goal."""
    out = set()
    for w in re.findall(r"[a-z][a-z']+", (text or "").lower()):
        w = w.replace("'s", "").strip("'")
        if len(w) < 3 or w in _STOP:
            continue
        for suf in ("ing", "ed", "es", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[: -len(suf)]
                break
        out.add(w)
    return out


def due_from(text: str, now: float) -> float | None:
    """The end of the day the text points to ("tomorrow", "on Friday", "in 3 days"), or None."""
    t = (text or "").lower()
    lt = time.localtime(now)
    midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    if re.search(r"\b(?:today|tonight|this (?:morning|afternoon|evening))\b", t):
        return midnight + DAY
    if "tomorrow" in t:
        return midnight + 2 * DAY
    m = re.search(r"\bin (a|an|\d+|two|three|four|five) (hour|hours|day|days|week|weeks)\b", t)
    if m:
        n = {"a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5}.get(m.group(1)) or int(m.group(1))
        unit = {"hour": 3600, "day": DAY, "week": 7 * DAY}[m.group(2).rstrip("s")]
        return now + n * unit
    for i, wd in enumerate(_WEEKDAYS):
        if re.search(rf"\b(?:on |next )?{wd}\b", t):
            ahead = (i - lt.tm_wday) % 7 or 7
            return midnight + (ahead + 1) * DAY
    if "next week" in t:
        return midnight + 8 * DAY
    return None


@dataclass
class Goal:
    id: int
    kind: str
    who: str
    phrase: str
    created: float
    due: float | None
    last_mentioned: float
    last_prompted: float | None
    prompts: int
    status: str
    rule: str
    closed_at: float | None = None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if s.strip()]


def extract(text: str, now: float) -> list[tuple[str, str, float | None, str]]:
    """(kind, phrase, due, rule) for each new goal in a message. Conservative: statements about the speaker's own life only."""
    out = []
    for s in _sentences(text):
        if s.endswith("?") or _QUESTION.match(s) or _HYPO.search(s):
            continue
        if _CLOSE.search(s):
            continue
        for n, rx in enumerate(_WAITING):
            if rx.search(s) and not _NEGATED.search(s[: rx.search(s).start()]):
                out.append(("waiting", _clip(s), due_from(s, now), f"waiting_{n + 1}"))
                break
        else:
            m = _PROJECT.search(s)
            if m and not _NEGATED.search(s[: m.start()]):
                out.append(("project", _clip(m.group(0)), None, "project_1"))
    return out[:2]


class Goals:
    def __init__(self, path: Path | str, clock=time.time):
        self.path, self.clock = Path(path), clock
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS goals (
                id INTEGER PRIMARY KEY, kind TEXT NOT NULL, who TEXT NOT NULL, phrase TEXT NOT NULL, created REAL NOT NULL,
                due REAL, last_mentioned REAL NOT NULL, last_prompted REAL, prompts INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'open', rule TEXT NOT NULL, closed_at REAL)""")
        self.last_any_prompt = 0.0

    # ---- reading ----
    def _row(self, r) -> Goal:
        return Goal(**{k: r[k] for k in r.keys()})

    def open(self, who: str | None = None) -> list[Goal]:
        q, a = "SELECT * FROM goals WHERE status='open'", []
        if who:
            q, a = q + " AND who=?", [who]
        return [self._row(r) for r in self.db.execute(q + " ORDER BY created", a)]

    def get(self, gid: int) -> Goal | None:
        r = self.db.execute("SELECT * FROM goals WHERE id=?", (gid,)).fetchone()
        return self._row(r) if r else None

    def all(self, limit: int = 100) -> list[Goal]:
        return [self._row(r) for r in self.db.execute("SELECT * FROM goals ORDER BY created DESC LIMIT ?", (limit,))]

    # ---- the page's actions ----
    def close(self, gid: int, status: str = "done") -> bool:
        with self.db:
            return self.db.execute("UPDATE goals SET status=?, closed_at=? WHERE id=? AND status='open'",
                                   (status, self.clock(), gid)).rowcount > 0

    def delete(self, gid: int) -> bool:
        with self.db:
            return self.db.execute("DELETE FROM goals WHERE id=?", (gid,)).rowcount > 0

    def add(self, kind: str, who: str, phrase: str, due: float | None = None, rule: str = "manual") -> int:
        now = self.clock()
        with self.db:
            cur = self.db.execute("INSERT INTO goals(kind,who,phrase,created,due,last_mentioned,rule) VALUES (?,?,?,?,?,?,?)",
                                  (kind, who, _clip(phrase), now, due, now, rule))
        return cur.lastrowid

    # ---- watching the conversation ----
    def observe(self, text: str, speaker: str | None) -> dict:
        """One user message: close goals it finishes, note mentions of open goals, add new ones. Returns what happened (ids only)."""
        now, who = self.clock(), (speaker if speaker and speaker != "unknown" else "someone")
        res = {"closed": [], "mentioned": [], "added": []}
        words = keys(text)
        cm = _CLOSE.search(text or "")
        closing = bool(cm) and not _NEGATED.search((text or "")[max(0, cm.start() - 24): cm.end()])
        for g in self.open(None if who == "someone" else who):
            overlap = words & keys(g.phrase)
            if overlap:
                with self.db:
                    self.db.execute("UPDATE goals SET last_mentioned=? WHERE id=?", (now, g.id))
                res["mentioned"].append(g.id)
                if closing:
                    self.close(g.id)
                    res["closed"].append(g.id)
        new_goals = extract(text, now)
        for kind, phrase, due, rule in new_goals:
            if any(keys(phrase) and len(keys(phrase) & keys(g.phrase)) >= max(2, len(keys(phrase)) // 2) for g in self.open(who)):
                continue   # already keeping this one in mind
            if len(self.open()) >= MAX_OPEN:
                break
            res["added"].append(self.add(kind, who, phrase, due, rule))
        self.expire(now)
        return res

    def expire(self, now: float | None = None) -> int:
        """Retention: an open goal untouched for RETENTION_DAYS is dropped; closed ones older than that are deleted."""
        now = now or self.clock()
        cut = now - RETENTION_DAYS * DAY
        with self.db:
            a = self.db.execute("UPDATE goals SET status='dropped', closed_at=? WHERE status='open' AND last_mentioned<? "
                                "AND (due IS NULL OR due<?)", (now, cut, cut)).rowcount
            b = self.db.execute("DELETE FROM goals WHERE status!='open' AND COALESCE(closed_at, created)<?", (cut,)).rowcount
        return a + b

    # ---- Awareness ----
    def salience(self, g: Goal, now: float) -> float:
        if g.kind == "waiting":
            s = 0.4 + (0.4 if g.due and g.due <= now else 0.0) + min(0.1, (now - g.created) / (3 * DAY) * 0.1)
        else:
            s = 0.3 + min(0.5, (now - g.last_mentioned) / DAY * 0.1)
        return round(min(0.9, s), 3)

    def bids(self, who: str | None = None) -> list[Bid]:
        now = self.clock()
        return [Bid(ref=f"goal:{g.id}", source="goals", salience=self.salience(g, now), conf=0.7, provenance=g.rule,
                    at=now, expires=now + 3 * 3600) for g in self.open(who)]

    # ---- the one consumer ----
    def eligible(self, g: Goal, now: float) -> bool:
        if now - g.created < MIN_AGE_S or now - g.last_mentioned < MIN_AGE_S:
            return False
        if g.last_prompted and now - g.last_prompted < PROMPT_GAP_S:
            return False
        if g.kind == "waiting":
            return bool(g.due and g.due <= now) or (g.due is None and now - g.created >= WAIT_LATER_S)
        return now - g.last_mentioned >= PROJECT_QUIET_S

    def pick(self, who: str | None, focus: list[str] | None = None) -> Goal | None:
        """The goal to raise now: from Awareness's spotlight when it has one, else the most salient eligible goal."""
        now = self.clock()
        who = who if who and who != "unknown" else "someone"   # typed with no voice check: the unattributed group (same as observe)
        if now - self.last_any_prompt < SESSION_GAP_S:
            return None
        mine = [g for g in self.open(who) if self.eligible(g, now)]
        if not mine:
            return None
        if focus:
            spot = [g for g in mine if f"goal:{g.id}" in focus]
            if spot:
                mine = spot
        return max(mine, key=lambda g: self.salience(g, now))

    def line(self, g: Goal) -> str:
        days = int((self.clock() - g.created) // DAY)
        ago = "earlier today" if days < 1 else "yesterday" if days == 1 else f"{days} days ago"
        if g.kind == "waiting":
            return (f"[Something still open: {ago} they told me they were waiting on this — \"{g.phrase}\" — so the time has "
                    "come. If it fits, I ask once how it turned out, warmly and briefly, before moving on. This is my one "
                    "question for this reply.]")
        return (f"[Something still open: {ago} they told me they were in the middle of this — \"{g.phrase}\". If it fits, I "
                "ask once how it's going and offer one small, practical suggestion, then move on. This is my one question for "
                "this reply.]")

    def mark_prompted(self, gid: int) -> None:
        now = self.clock()
        self.last_any_prompt = now
        with self.db:
            self.db.execute("UPDATE goals SET last_prompted=?, prompts=prompts+1 WHERE id=?", (now, gid))

    def snapshot(self) -> dict:
        o = self.open()
        return {"open": len(o), "waiting": sum(g.kind == "waiting" for g in o), "project": sum(g.kind == "project" for g in o)}
