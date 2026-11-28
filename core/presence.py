"""Camera presence (Phase 5): camera events -> awareness -> a one-time note for Echo's next reply. Never an unprompted announcement.

Pipeline: carport/patio camera motion events (data/watch/events.jsonl, already local, no new frames are taken or stored here) -> this module decides when a person
ARRIVED on a near-house view or LEFT -> Awareness gets a bid (source "camera") -> if someone talks to Echo within a few minutes, the reply carries one short
note so he can mention it naturally ("I saw someone at the back door a few minutes ago"). One note per visit: repeated detections of the same visit never repeat it.
It does NOT identify anyone: a detection is "a person". Raw face detection is not identity (names come only from the separate recognition that greetings use).
Pure rules, no model, no network, no file writes.
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NEAR_HOUSE = {"back door", "treat time", "cats area", "raccoon path", "side yard"}      # same list as echolink/sweeplogic.py
MIN_CONF = 0.45          # a weak 0.29 "person" on the street is not a visit
LEAVE_S = 300            # no person for 5 minutes = they left
REARM_S = 900            # the same view is not announced again within 15 minutes
NOTE_WINDOW_S = 600      # the note rides only on a reply within 10 minutes of the arrival


def _ts(s: str) -> float:
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S").timestamp()
    except (TypeError, ValueError):
        return 0.0


def _person_conf(ev: dict) -> float:
    seen = ev.get("seen")
    if isinstance(seen, str):
        try:
            seen = json.loads(seen.replace("'", '"'))
        except ValueError:
            seen = []
    return max((float(x.get("best_conf", 0)) for x in (seen or []) if isinstance(x, dict) and x.get("what") == "person"), default=0.0)


class Presence:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.pos = 0.0                         # newest event time already read
        self.here: dict | None = None          # {"view", "since", "last"} while someone is on a near-house view
        self.last_announced: dict[str, float] = {}
        self.pending: dict | None = None       # the arrival waiting for a reply to carry it
        self.log: list[dict] = []

    def feed(self, events: list[dict]) -> list[dict]:
        """Newest-last motion events -> transitions [{"kind": "arrive"|"leave"|"quiet", "view", "at", "why"}]. Safe to call repeatedly with overlapping lists."""
        out = []
        for ev in sorted((e for e in events if e.get("type") == "motion"), key=lambda e: _ts(e.get("start", ""))):
            t = _ts(ev.get("start", ""))
            if t <= self.pos:
                continue
            self.pos = t
            view, conf = str(ev.get("view", "")), _person_conf(ev)
            if conf < MIN_CONF or view not in NEAR_HOUSE:
                continue
            if self.here is None:
                if t - self.last_announced.get(view, 0) < REARM_S:
                    out.append({"kind": "quiet", "view": view, "at": t, "why": "same view announced recently"})
                else:
                    self.here = {"view": view, "since": t, "last": t}
                    self.last_announced[view] = t
                    self.pending = {"view": view, "at": t, "told": False}
                    out.append({"kind": "arrive", "view": view, "at": t, "why": f"person {conf:.2f}"})
            else:
                self.here["last"] = t
        now = self.clock()
        if self.here and now - self.here["last"] > LEAVE_S:
            out.append({"kind": "leave", "view": self.here["view"], "at": self.here["last"], "why": f"no person for {LEAVE_S // 60} min"})
            self.here = None
        self.log = (self.log + out)[-50:]
        return out

    def bids(self, Bid) -> list:
        """Awareness bids for a visit in progress or just ended (salience falls with age)."""
        now, out = self.clock(), []
        if self.here:
            out.append(Bid(ref=f"camera:{self.here['view']}", source="camera", salience=0.7, conf=0.6, provenance="presence", at=now, expires=now + 120))
        return out

    def note(self) -> str:
        """One short note for the next reply, once per arrival, only while it is still recent. '' otherwise."""
        p = self.pending
        if not p or p["told"] or self.clock() - p["at"] > NOTE_WINDOW_S:
            return ""
        p["told"] = True
        mins = max(1, round((self.clock() - p["at"]) / 60))
        return (f"[Camera: a person was seen at the {p['view']} about {mins} minute{'s' if mins != 1 else ''} ago (not identified). If it fits what they are saying, "
                "I may mention it once, plainly; if it doesn't fit I say nothing about it.]")


def read_events(path: Path | None = None, n: int = 120) -> list[dict]:
    import os
    p = path or Path(os.environ.get("ECHO_EVENTS_FILE") or ROOT / "data" / "watch" / "events.jsonl")   # the env name is for tests only
    try:
        lines = p.read_text().splitlines()[-n:]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out
