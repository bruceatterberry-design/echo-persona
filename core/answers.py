"""Echo's answer book: general questions he looked up on the web, kept so the next time he already knows.

the owner (2026-11-15): "when I ask Echo a search question, let him act like a regular search engine and look it up online
if he doesn't have it stored locally, and remember the question and answer for next time."

How it works (core/server.py calls these; everything here is plain code, no LLM):
- is_general(text): a general-knowledge question (who/what/when/where/how many...), not about the owner, the loved one, Echo or the
  family, and not something with its own route (weather, menus, events, phone numbers, the clock, sums).
- Book.find(text): the same question asked before (same key words), not expired -> Echo answers from the saved answer.
- Not in the book -> server.py runs the web search first (the same safe path as "look it up": core/search.py + core/web.py).
- Book.save(...): after an answer that rests on a page he really read, the question + answer + sources are kept.
  Things that change (scores, prices, news, "today") expire in hours, everything else in months.
Privacy: only the question's words go to the search engine, and only for questions with no personal words in them.
the loved one's questions are kept (the answers help anyone) but are masked in the list the owner can see (the loved one's school life is private).
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

DEFAULTS = {"enabled": True, "stable_days": 180, "volatile_hours": 6, "max_answers": 20000, "import_days": 365, "match": 0.8}


def settings(path: Path | None) -> dict:
    cfg = dict(DEFAULTS)
    try:
        if path and Path(path).exists():
            cfg.update({k: v for k, v in json.loads(Path(path).read_text()).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return cfg


_LEAD = re.compile(r"^\W*(?:(?:hey|hi|ok(?:ay)?|so|and|well|um|uh)[, ]+)*(?:echo[, ]+)?(?:(?:please|can you tell me|could you tell me|"
                   r"tell me|i was wondering|i wonder)[, ]+)*", re.I)
_AUX = r"(?:is|are|was|were|does|did|do|can|could|will|would|has|have|had|many|much|long|old|tall|far|big|deep|high|fast|often|come|about|kind|type|sort|to)"
_STARTS = re.compile(rf"^(?:(?:who|whom|whose|what|when|where|which|why|how)(?:'s|’s)\b|(?:who|whom|whose|what|when|where|which|why|how)\s+{_AUX}\b|(?:who|whom)\s+(?!a\b|the\b)\w+|"
                     r"(?:is|are|was|were|does|did)\s+\w+|define\b|explain\b|meaning of\b|difference between\b)", re.I)
# anything about the people, the house or Echo himself is memory business, never a web search
_PERSONAL = re.compile(r"\b(?:i|i'm|i've|i'll|me|my|mine|myself|we|us|our|ours|you|your|yours|yourself|echo|loved_one|owner|owner|mom|mother|father|"
                       r"milo|remember|feel|feeling|think|opinion|favou?rite|here|home|near me|calendar|schedule|reminder|"
                       r"password|account|bank|prescription|medication|doctor|appointment|student|students)\b", re.I)
# 2026-11-24 (log review): "Did anything happen at the carport?" searched Facebook posts from Santa Rosa and "What's the name of the path
# that they're on?" found a TV show. Questions about this house, its cameras, the machines Echo runs on, or a follow-up whose "they/that/those"
# points back into the conversation are answered from memory, the camera log and the plugins, never by a web search.
_LOCAL = re.compile(r"\b(?:carport|patio|porch|back ?yard|front yard|side yard|back door|front door|garage|driveway|raccoon path|cat house|"
                    r"cameras?|security cam\w*|footage|doorbell|thermostat|this (?:mac|computer|house|home)|the (?:house|mesh|tower|laptop|mac)|"
                    r"mesh network|my (?:mac|computer)|which (?:models?|computers?)|what models?|"
                    r"they(?:'re|’re| are)?|them|those|these|that (?:one|path|place|thing)|(?:the )?same (?:one|place|path))\b", re.I)
_OWN_ROUTE = re.compile(r"\b(?:weather|forecast|temperature outside|radar|what time|what day|what(?:'s| is) (?:the )?(?:date|time)|"
                        r"today'?s date|how many (?:days|weeks|months) (?:until|till|to)|joke|riddle|play|song for me)\b", re.I)
_SUM = re.compile(r"\d\s*(?:\+|-|\*|×|x|/|÷|plus|minus|times|divided by)\s*\d|\b(?:square root|percent of|calculate)\b", re.I)
_PUZZLE = re.compile(r"\b(?:what|which)\s+(?:comes|is|number\s+comes)\s+next\b|\b(?:next|missing)\s+(?:number|term|value)\b|(?:\d+\s*,\s*){3,}\d+", re.I)   # a number sequence to work out: not a web question
_VOLATILE = re.compile(r"\b(?:today|tonight|now|right now|current(?:ly)?|latest|recent(?:ly)?|this (?:morning|week|weekend|month|year)|"
                       r"yesterday|last night|tomorrow|scores?|prices?|cost of|how much (?:is|does|are)|stocks?|news|won|wins?|winner|"
                       r"standings|playoffs?|released?|new|open(?:ing)? hours|trending|breaking)\b", re.I)
STOP = set("a an the is are was were do does did of to in on at for about what who whom whose when where why how which tell "
           "can could would will please echo it that this there be have has had and or as by with from its it's".split())
_NO_ANSWER = re.compile(r"\b(?:i )?(?:couldn'?t|could not|wasn'?t able|was not able|can'?t|cannot|didn'?t find|did not find|"
                        r"don'?t know|do not know|no idea|not sure|(?:does|do|did)(?:n'?t| not) (?:list|say|give|mention|have|cover|include|show|specify|provide)|"
                        r"no (?:specific )?(?:information|details|events)|unable to|not available)\b", re.I)


def clean(text: str) -> str:
    t = re.sub(r"\[[^\]]*\]\s*", "", text or "").strip()
    return _LEAD.sub("", t).strip()


def is_general(text: str) -> bool:
    """A general-knowledge question that the web can answer and nothing else already handles."""
    t = clean(text)
    if len(t.split()) < 4 or len(t) > 300 or not (_STARTS.search(t) or (t.endswith("?") and re.match(r"^(?:who|what|when|where|which|why|how)\b", t, re.I))):
        return False
    if _PERSONAL.search(t) or _LOCAL.search(t) or _OWN_ROUTE.search(t) or _SUM.search(t) or _PUZZLE.search(t):
        return False
    return True


def volatile(text: str) -> bool:
    return bool(_VOLATILE.search(text or ""))


def key_words(text: str) -> frozenset:
    out = set()
    for w in re.findall(r"[a-z0-9']+", clean(text).lower()):
        w = w.strip("'")
        if w in STOP or not (w.isdigit() or len(w) > 2):
            continue
        out.add(w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w)
    return frozenset(out)


def query(text: str) -> str:
    """The words sent to the search engine: the question itself, without 'hey Echo' or the question mark."""
    return re.sub(r"\s+", " ", clean(text)).strip(" ?.!,")[:200]


def says_no_answer(reply: str) -> bool:
    return bool(_NO_ANSWER.search((reply or "")[:240]))


# the loved one's MSD (moderate and severe disabilities) classroom material: "make a data sheet for ..." -> Echo looks the topic up first
# when he has nothing stored, then writes the sheet. Only the topic words go to the search engine; if a student's name from
# her roster is in the request, nothing is searched (teacher/deid.py scrub must leave the words unchanged).
_MATERIAL = re.compile(r"\b(?:data[- ]?(?:collection )?sheets?|data collection|tally sheets?|tracking sheets?|task analys[ei]s|"
                       r"progress monitoring (?:sheet|form))\b", re.I)
_MAKE = re.compile(r"\b(?:make|create|build|write|prepare|draft|design|put together|generate|need|can i (?:get|have)|help me with)\b", re.I)
_MAT_LEAD = re.compile(r"\b(?:hey|hi|ok(?:ay)?|echo|please|can you|could you|would you|i need|i want|for me|me|an?|the|some)\b[, ]*", re.I)

MATERIAL_HINT = ("[the loved one asked for classroom material for her MSD (moderate and severe disabilities) students. Use what the searched pages say "
                 "and what you already know, then write the sheet itself: a title, the skill or goal, how to score it, and a simple table "
                 "with columns for date, trial or step, level of prompting and notes. Keep it plain and printable. Never put a student's name "
                 "on it (use a blank line for the name). Say which site your ideas came from.]")


_LAYOUT = re.compile(r"\b(?:tables?|charts?|worksheets?|checklists?|rubrics?|graphic organizers?|visual schedules?|templates?)\b", re.I)
_CLASSROOM = re.compile(r"\b(?:msd|students?|class(?:room)?|iep|teach\w*|lessons?|goals?|objectives?)\b", re.I)


DOC_HINT = ("[the loved one asked you to create a document. Look the topic up only if you need to. Then answer in ONE or TWO short sentences: say what "
            "you are making and that it will appear full screen on her tablet for her to approve before it is saved to her Google AI Documents "
            "folder. Do NOT write the document itself in your reply.]")


def is_material(text: str, speaker: str | None = None) -> bool:
    """A request to make classroom material. Data sheets always count; a plain "create a table" counts when the loved one asks
    (2026-11-15: the loved one's "create a table" got no search) or the words say it is for the classroom."""
    t = clean(text)
    if not _MAKE.search(t) or len(t.split()) < 3:
        return False
    return bool(_MATERIAL.search(t)) or (bool(_LAYOUT.search(t)) and ((speaker or "").lower() == "loved_one" or bool(_CLASSROOM.search(t))))


def material_query(text: str, roster: list[dict] | None = None) -> str | None:
    """The search words for a material request, or None if a student's name is in it (nothing is sent anywhere)."""
    t = re.sub(r"\s+", " ", _MAT_LEAD.sub(" ", clean(text))).strip(" ?.!,")
    if roster:
        try:
            from teacher import deid
            if deid.scrub(t, roster) != t:
                return None
        except Exception:  # noqa: BLE001
            return None
    t = re.sub(r"\b(?:make|create|build|write|prepare|draft|design|put together|generate|need|get|have)\b", " ", t, flags=re.I)
    return (re.sub(r"\s+", " ", t).strip()[:160] + " moderate severe disabilities classroom").strip()


class Book:
    def __init__(self, path: Path, cfg: dict | None = None):
        self.path = Path(path)
        self.cfg = cfg or dict(DEFAULTS)
        self.lock = threading.Lock()
        with self._db() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS answers (id INTEGER PRIMARY KEY, key TEXT NOT NULL, question TEXT NOT NULL,
                         answer TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]', asker TEXT, saved REAL NOT NULL,
                         expires REAL NOT NULL, uses INTEGER NOT NULL DEFAULT 0, last_used REAL)""")
            c.execute("CREATE INDEX IF NOT EXISTS answers_key ON answers(key)")
            c.execute("""CREATE TABLE IF NOT EXISTS searches (id INTEGER PRIMARY KEY, asker TEXT NOT NULL, question TEXT NOT NULL,
                         norm TEXT NOT NULL, at REAL NOT NULL, times INTEGER NOT NULL DEFAULT 1)""")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS searches_who ON searches(asker, norm)")
            cols = {r[1] for r in c.execute("PRAGMA table_info(answers)")}
            for col in ("source", "ext_id"):   # imported history (core/chatimport.py): where it came from, and its id there
                if col not in cols:
                    c.execute(f"ALTER TABLE answers ADD COLUMN {col} TEXT")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS answers_ext ON answers(source, asker, ext_id) WHERE ext_id IS NOT NULL")

    def _db(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=2)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def find(self, text: str, now: float | None = None, speaker: str | None = None) -> dict | None:
        """The saved answer for the same question (same key words, 80%+ overlap), or None. Counts the use."""
        now = now or time.time()
        words = key_words(text)
        if len(words) < 2:
            return None
        k = " ".join(sorted(words))
        with self.lock, self._db() as c:
            # web answers (source empty) are for everyone; imported chat history is only for the person it came from
            rows = c.execute("SELECT * FROM answers WHERE expires > ? AND (COALESCE(source,'') = '' OR (asker IS NOT NULL AND asker = ?))",
                             (now, (speaker or "").lower())).fetchall()
            best, best_s = None, 0.0
            for r in rows:
                if r["key"] == k:
                    best, best_s = r, 1.0
                    break
                other = frozenset(r["key"].split())
                s = len(words & other) / len(words | other)
                if s >= float(self.cfg["match"]) and s > best_s:
                    best, best_s = r, s
            if best is None:
                return None
            c.execute("UPDATE answers SET uses = uses + 1, last_used = ? WHERE id = ?", (now, best["id"]))
            return {"id": best["id"], "question": best["question"], "answer": best["answer"],
                    "sources": json.loads(best["sources"] or "[]"), "saved": best["saved"]}

    def save(self, question: str, answer: str, sources: list[dict], asker: str | None = None, now: float | None = None) -> int | None:
        """Keep (or refresh) the answer. Returns its id, or None when it isn't worth keeping."""
        now = now or time.time()
        answer = re.sub(r"\s+", " ", answer or "").strip()
        words = key_words(question)
        if len(words) < 2 or len(answer) < 20 or says_no_answer(answer) or not sources:
            return None
        k = " ".join(sorted(words))
        life = float(self.cfg["volatile_hours"]) * 3600 if volatile(question) else float(self.cfg["stable_days"]) * 86400
        src = json.dumps([{"title": str(s.get("title", ""))[:120], "url": str(s.get("url", ""))} for s in sources[:4]])
        with self.lock, self._db() as c:
            old = c.execute("SELECT id, uses FROM answers WHERE key = ?", (k,)).fetchone()
            if old:
                c.execute("UPDATE answers SET question=?, answer=?, sources=?, asker=?, saved=?, expires=? WHERE id=?",
                          (clean(question)[:300], answer[:1500], src, asker, now, now + life, old["id"]))
                return old["id"]
            cur = c.execute("INSERT INTO answers (key, question, answer, sources, asker, saved, expires, last_used) VALUES (?,?,?,?,?,?,?,?)",
                            (k, clean(question)[:300], answer[:1500], src, asker, now, now + life, now))
            c.execute("DELETE FROM answers WHERE expires <= ?", (now,))
            over = c.execute("SELECT COUNT(*) FROM answers").fetchone()[0] - int(self.cfg["max_answers"])
            if over > 0:
                c.execute("DELETE FROM answers WHERE id IN (SELECT id FROM answers ORDER BY COALESCE(last_used, saved) LIMIT ?)", (over,))
            return cur.lastrowid

    def log_search(self, asker: str | None, question: str, now: float | None = None) -> bool:
        """Remember that `asker` searched for this (their tablet's History bar). Only owner / loved_one have a history."""
        asker = (asker or "").lower()
        q = re.sub(r"\s+", " ", clean(question)).strip()[:200]
        if asker not in ("owner", "loved_one") or len(q) < 4:
            return False
        norm = q.lower().strip(" ?.!")
        with self.lock, self._db() as c:
            c.execute("INSERT INTO searches (asker, question, norm, at) VALUES (?,?,?,?) ON CONFLICT(asker, norm) DO UPDATE SET "
                      "at = excluded.at, times = times + 1, question = excluded.question", (asker, q, norm, now or time.time()))
            c.execute("DELETE FROM searches WHERE asker = ? AND id NOT IN (SELECT id FROM searches WHERE asker = ? ORDER BY at DESC LIMIT 500)",
                      (asker, asker))
        return True

    def history(self, asker: str | None, limit: int = 100) -> list[dict]:
        """This person's past searches, newest first. Never anyone else's."""
        with self.lock, self._db() as c:
            rows = c.execute("SELECT question, at, times FROM searches WHERE asker = ? ORDER BY at DESC LIMIT ?",
                             ((asker or "").lower(), limit)).fetchall()
        return [{"q": r["question"], "at": int(r["at"]), "n": r["times"]} for r in rows]

    def forget_history(self, asker: str | None) -> int:
        with self.lock, self._db() as c:
            return c.execute("DELETE FROM searches WHERE asker = ?", ((asker or "").lower(),)).rowcount

    def import_pairs(self, source: str, owner: str, pairs: list[tuple], now: float | None = None) -> tuple[int, int]:
        """Keep imported (ext_id, question, answer) triples for `owner`. Returns (added, skipped: already there / not useful)."""
        now = now or time.time()
        added = skipped = 0
        life = float(self.cfg.get("import_days", 365)) * 86400
        with self.lock, self._db() as c:
            for ext_id, q, a in pairs:
                q, a = clean(q)[:300], re.sub(r"\s+", " ", a or "").strip()[:1500]
                words = key_words(q)
                if len(words) < 2 or len(a) < 20 or volatile(q) or says_no_answer(a):
                    skipped += 1
                    continue
                try:
                    c.execute("INSERT INTO answers (key, question, answer, sources, asker, saved, expires, last_used, source, ext_id) "
                              "VALUES (?,?,?,?,?,?,?,?,?,?)", (" ".join(sorted(words)), q, a, "[]", owner.lower(), now, now + life, None, source, ext_id))
                    added += 1
                except sqlite3.IntegrityError:
                    skipped += 1
        return added, skipped

    def items(self, limit: int = 200, now: float | None = None) -> list[dict]:
        """For the owner's list. the loved one's entries are masked (her work and questions are private)."""
        now = now or time.time()
        with self.lock, self._db() as c:
            rows = c.execute("SELECT * FROM answers WHERE expires > ? ORDER BY COALESCE(last_used, saved) DESC LIMIT ?",
                             (now, limit)).fetchall()
        out = []
        for r in rows:
            private = (r["asker"] or "").lower() == "loved_one"
            out.append({"id": r["id"], "question": "(a question the loved one asked)" if private else r["question"],
                        "answer": "" if private else r["answer"], "sources": [] if private else json.loads(r["sources"] or "[]"),
                        "saved": r["saved"], "expires": r["expires"], "uses": r["uses"], "source": r["source"] or "web"})
        return out

    def forget(self, answer_id: int) -> bool:
        with self.lock, self._db() as c:
            return c.execute("DELETE FROM answers WHERE id = ?", (answer_id,)).rowcount > 0

    def count(self) -> int:
        with self.lock, self._db() as c:
            return c.execute("SELECT COUNT(*) FROM answers").fetchone()[0]


def note_for(hit: dict) -> str:
    """The one-time note added to the message when the answer is already in the book (stripped from history like every [..] note)."""
    when = time.strftime("%B %-d, %Y", time.localtime(hit["saved"]))
    src = "; ".join(s["title"] or s["url"] for s in hit["sources"][:2])
    return (f"[You already looked this question up on {when} and kept the answer: \"{hit['answer']}\" "
            f"{('Source: ' + src + '. ') if src else ''}Answer from it in your own words, naturally, without searching again and "
            f"without saying you're reading from notes. If the owner says it's wrong or asks you to check again, say you'll look it up again.]")
