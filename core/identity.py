"""Who was that? The core's side of Echo's recognition (2026-11-18): cards for the Home plugin's "Who?" screen, saving the owner's answers, and what Echo may say about it.

The camera pictures are identified by scripts/identity_worker.py (a separate background program: OpenCV + DINOv2, which the core's environment does not have). It writes
data/faces/faces.sqlite. This module only READS and LABELS that database, with the standard library, so the core can use it directly:
  pending()        the unknown (or guessed) subjects waiting for a name, one card per visit (track), newest first
  label()          the owner's answer for one card: a name, "stranger" (never name them) or "skip"; applies to the whole visit and teaches the worker (its next batch reloads labels)
  names()          the names the owner has used (with what they are to him), for the quick-pick buttons
  named_recent()   who was recognised lately, for Echo's camera note
  ask_candidate()  ONE unfamiliar subject Echo may mention to the owner (marks it asked, so he asks each only once)
Nothing here names anyone by itself: a name only ever comes from the owner (a click on a card, or an answer he gave).
"""
from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "faces" / "faces.sqlite"
NAME = re.compile(r"^[A-Za-z][A-Za-z '.’-]{0,39}$")
LABELABLE = ("unknown", "auto", "skipped")


def _db(root: Path = ROOT) -> sqlite3.Connection | None:
    p = root / "data" / "faces" / "faces.sqlite"
    if not p.is_file():
        return None
    c = sqlite3.connect(p, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def _ready(c: sqlite3.Connection) -> bool:
    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {"subjects", "people", "faces"} <= have


def pending(limit: int = 12, root: Path = ROOT) -> list[dict]:
    c = _db(root)
    if c is None:
        return []
    try:
        if not _ready(c):
            return []
        rows = c.execute(
            """SELECT s.id, s.at, s.view, s.kind, s.crop, s.status, s.note, s.conf, s.track, p.name AS guess,
                      (SELECT COUNT(*) FROM subjects t WHERE t.track=s.track) AS visits
               FROM subjects s LEFT JOIN people p ON p.id=s.person
               WHERE s.status IN ('unknown','auto') AND s.id = (SELECT t.id FROM subjects t WHERE t.track=s.track AND t.status IN ('unknown','auto')
                                                                 ORDER BY (t.note IS NULL OR t.note NOT LIKE 'no face%') DESC, t.conf*t.w DESC LIMIT 1)
               ORDER BY (s.kind='strange') DESC, s.at DESC LIMIT ?""", (limit,)).fetchall()
        return [{"id": r["id"], "at": r["at"], "view": r["view"], "kind": r["kind"], "crop": r["crop"], "guess": r["guess"], "visits": r["visits"],
                 "note": r["note"] or ""} for r in rows if re.fullmatch(r"[A-Za-z0-9._-]{1,120}\.jpg", r["crop"] or "")]
    except sqlite3.Error:
        return []
    finally:
        c.close()


def counts(root: Path = ROOT) -> dict:
    c = _db(root)
    if c is None:
        return {"waiting": 0, "named": 0}
    try:
        if not _ready(c):
            return {"waiting": 0, "named": 0}
        w = c.execute("SELECT COUNT(DISTINCT track) FROM subjects WHERE status IN ('unknown','auto')").fetchone()[0]
        n = c.execute("SELECT COUNT(*) FROM subjects WHERE status='named'").fetchone()[0]
        return {"waiting": w, "named": n}
    except sqlite3.Error:
        return {"waiting": 0, "named": 0}
    finally:
        c.close()


WAITING = ("unknown", "auto", "skipped")


def clear_waiting(root: Path = ROOT) -> dict:
    """The Who? screen's "Clear all" (the owner, 2026-11-19): every picture still waiting for a name is removed from the screen and its picture file deleted.
    People the owner already named, and strangers he marked, are never touched (a picture file one of them still uses is kept). The rows stay, marked
    'cleared', so the recognition worker's old snapshots don't bring the same pictures back; new visitors still appear as usual."""
    c = _db(root)
    if c is None:
        return {"ok": False, "why": "Echo's recognition isn't set up yet."}
    try:
        if not _ready(c):
            return {"ok": False, "why": "Echo's recognition isn't set up yet."}
        mark = ",".join("?" * len(WAITING))
        gone = c.execute(f"SELECT id, crop FROM subjects WHERE status IN ({mark})", WAITING).fetchall()
        if not gone:
            return {"ok": True, "say": "Nothing was waiting.", "cleared": 0}
        keep = {r[0] for r in c.execute(f"SELECT crop FROM subjects WHERE status NOT IN ({mark}) AND crop IS NOT NULL", WAITING)}
        keep |= {r[0] for r in c.execute("SELECT crop FROM faces WHERE person IS NOT NULL AND crop IS NOT NULL")}
        crops = root / "data" / "faces" / "crops"
        removed = 0
        for _id, crop in gone:
            if crop and crop not in keep and re.fullmatch(r"[A-Za-z0-9._-]{1,120}\.jpg", crop):
                try:
                    (crops / crop).unlink()
                    removed += 1
                except OSError:
                    pass
        c.execute(f"UPDATE subjects SET status='cleared', crop=NULL WHERE status IN ({mark})", WAITING)
        c.commit()
        return {"ok": True, "say": f"Cleared {len(gone)} picture{'s' if len(gone) != 1 else ''}. The people you named are kept.", "cleared": len(gone), "files": removed}
    except sqlite3.Error:
        return {"ok": False, "why": "I couldn't clear them just now. Try again in a moment."}
    finally:
        c.close()


def trim_waiting(keep: int = 10, root: Path = ROOT) -> dict:
    """the owner, 2026-11-26: over 2,500 pictures were waiting on the Who? screen. Only the top `keep` visits (the same order the screen shows: unusual
    things first, then newest) stay waiting; every other waiting picture is cleared and its file deleted, exactly as "Clear all" does. Named people,
    strangers and any crop they use are never touched. Runs after each recognition pass, so the pile cannot grow again."""
    c = _db(root)
    if c is None:
        return {"ok": False, "cleared": 0}
    try:
        if not _ready(c):
            return {"ok": False, "cleared": 0}
        mark = ",".join("?" * len(WAITING))
        tracks = [r["track"] for r in c.execute(
            f"""SELECT s.track FROM subjects s WHERE s.status IN ('unknown','auto') AND s.track IS NOT NULL
                  AND s.id = (SELECT t.id FROM subjects t WHERE t.track=s.track AND t.status IN ('unknown','auto')
                              ORDER BY (t.note IS NULL OR t.note NOT LIKE 'no face%') DESC, t.conf*t.w DESC LIMIT 1)
                ORDER BY (s.kind='strange') DESC, s.at DESC LIMIT ?""", (keep,))]
        tm = ",".join("?" * len(tracks))
        extra = f" AND (track IS NULL OR track NOT IN ({tm}))" if tracks else ""
        gone = c.execute(f"SELECT id, crop FROM subjects WHERE status IN ({mark}){extra}", (*WAITING, *tracks)).fetchall()
        if not gone:
            return {"ok": True, "cleared": 0}
        used = {r[0] for r in c.execute(f"SELECT crop FROM subjects WHERE crop IS NOT NULL AND NOT (status IN ({mark}){extra})", (*WAITING, *tracks))}
        used |= {r[0] for r in c.execute("SELECT crop FROM faces WHERE person IS NOT NULL AND crop IS NOT NULL")}
        crops = root / "data" / "faces" / "crops"
        removed = 0
        for _id, crop in gone:
            if crop and crop not in used and re.fullmatch(r"[A-Za-z0-9._-]{1,120}\.jpg", crop):
                try:
                    (crops / crop).unlink()
                    removed += 1
                except OSError:
                    pass
        c.execute(f"UPDATE subjects SET status='cleared', crop=NULL WHERE status IN ({mark}){extra}", (*WAITING, *tracks))
        c.commit()
        return {"ok": True, "cleared": len(gone), "files": removed}
    except sqlite3.Error:
        return {"ok": False, "cleared": 0}
    finally:
        c.close()


def names(root: Path = ROOT) -> list[dict]:
    c = _db(root)
    if c is None:
        return []
    try:
        if not _ready(c):
            return []
        return [{"name": r["name"], "relation": r["relation"] or "", "pet": r["kind"] == "pet"}
                for r in c.execute("SELECT name, relation, kind FROM people WHERE name IS NOT NULL ORDER BY (kind='pet'), name")]
    except sqlite3.Error:
        return []
    finally:
        c.close()


def label(subject_id: int, name: str, root: Path = ROOT, now: float | None = None) -> dict:
    """the owner answered a card. `name`: a name, "stranger" (never name them), "skip" (stop asking about this visit). Returns {"ok", "say"}."""
    name = " ".join(str(name or "").split())
    low = name.lower()
    if low not in ("stranger", "a stranger", "skip") and not NAME.match(name):
        return {"ok": False, "why": "Please type a name (letters only)."}
    c = _db(root)
    if c is None:
        return {"ok": False, "why": "Echo's recognition isn't set up yet."}
    now = now or time.time()
    try:
        if not _ready(c):
            return {"ok": False, "why": "Echo's recognition isn't set up yet."}
        s = c.execute("SELECT id, kind, track FROM subjects WHERE id=?", (int(subject_id),)).fetchone()
        if s is None:
            return {"ok": False, "why": "That card is gone."}
        ids = [r[0] for r in c.execute("SELECT id FROM subjects WHERE track=? AND status IN ('unknown','auto','skipped')", (s["track"],))] or [s["id"]]
        mark = ",".join("?" * len(ids))
        if low == "skip":
            c.execute(f"UPDATE subjects SET status='skipped' WHERE id IN ({mark})", ids)
            say = "Okay, I won't ask about this one."
        elif low in ("stranger", "a stranger"):
            c.execute("INSERT INTO people(kind,note,made) VALUES ('stranger','marked a stranger by the owner (Who? card)',?)", (now,))
            pid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
            c.execute(f"UPDATE subjects SET status='stranger', person=NULL, sim=1 WHERE id IN ({mark})", ids)
            c.execute(f"UPDATE faces SET person=?, by='owner', sim=1 WHERE id IN (SELECT face FROM subjects WHERE id IN ({mark}) AND face IS NOT NULL)", [pid, *ids])
            say = "Got it, a stranger. I won't name them."
        else:
            r = c.execute("SELECT id FROM people WHERE lower(name)=lower(?)", (name,)).fetchone()
            if r:
                pid = r[0]
            else:
                kind = "person" if s["kind"] == "person" else "pet"
                try:
                    c.execute("INSERT INTO people(name,kind,note,made) VALUES (?,?,?,?)", (name, kind, "named by the owner (Who? card)", now))
                    pid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
                except sqlite3.IntegrityError:
                    pid = c.execute("SELECT id FROM people WHERE lower(name)=lower(?)", (name,)).fetchone()[0]
            c.execute(f"UPDATE subjects SET status='named', person=?, sim=1 WHERE id IN ({mark})", [pid, *ids])
            c.execute(f"UPDATE faces SET person=?, by='owner', sim=1 WHERE id IN (SELECT face FROM subjects WHERE id IN ({mark}) AND face IS NOT NULL)", [pid, *ids])
            say = f"Thank you, that's {name}. I'll remember."
        c.commit()
        return {"ok": True, "say": say, "applied": len(ids)}
    except sqlite3.Error:
        return {"ok": False, "why": "I couldn't save that just now. Try again in a moment."}
    finally:
        c.close()


def named_recent(hours: float = 6, root: Path = ROOT, now: float | None = None) -> list[dict]:
    """Subjects the camera recognised (the owner's labels or confident matches) lately, newest first, one line per visit."""
    c = _db(root)
    if c is None:
        return []
    now = now or time.time()
    lo = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - hours * 3600))
    try:
        if not _ready(c):
            return []
        rows = c.execute("""SELECT p.name, s.kind, s.view, MAX(s.at) AS at, COUNT(*) AS n FROM subjects s JOIN people p ON p.id=s.person
                            WHERE s.status IN ('named','auto') AND p.name IS NOT NULL AND s.at>=? GROUP BY s.track ORDER BY at DESC LIMIT 12""", (lo,)).fetchall()
        return [{"name": r["name"], "kind": r["kind"], "view": r["view"], "at": r["at"]} for r in rows]
    except sqlite3.Error:
        return []
    finally:
        c.close()


_last_ask = [0.0]


def ask_candidate(root: Path = ROOT, now: float | None = None, within_hours: float = 12, gap_s: float = 1800) -> dict | None:
    """One unfamiliar subject worth mentioning to the owner (strange things and people first), recent, never asked before. Marks it asked."""
    now = now or time.time()
    if 0 <= now - _last_ask[0] < gap_s:                 # never more than one such question per half hour (a 'last time' in the future, e.g. after a clock change, blocks nothing)
        return None
    c = _db(root)
    if c is None:
        return None
    lo = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - within_hours * 3600))
    try:
        if not _ready(c):
            return None
        r = c.execute("""SELECT id, at, view, kind, track FROM subjects WHERE status='unknown' AND asked IS NULL AND at>=? AND kind IN ('strange','person','cat','dog')
                         ORDER BY (kind='strange') DESC, (kind='person') DESC, at DESC LIMIT 1""", (lo,)).fetchone()
        if r is None:
            return None
        c.execute("UPDATE subjects SET asked=? WHERE track=?", (now, r["track"]))
        c.commit()
        _last_ask[0] = now
        return {"id": r["id"], "at": r["at"], "view": r["view"], "kind": r["kind"]}
    except sqlite3.Error:
        return None
    finally:
        c.close()
