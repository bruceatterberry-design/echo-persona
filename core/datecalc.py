"""Date and clock arithmetic done exactly, not by the language model (the owner, 2026-11-01, after Stage 8).

The local model got "If today is Wednesday, what day will it be in 10 days?" wrong in 17 of the benchmark runs and a
"leaves at 2:45, takes 1 hour 50 minutes" train sum wrong 4 times. Here plain code works it out; core/server.py adds
the result as a one-time note ("[Date check: …]", stripped from history) and the model just says it in his words.
No LLM call, no network. Recognises:
  weekday + N days/weeks       "if today is Wednesday, what day will it be in 10 days" / "what day is it in 3 days"
  date + N days/weeks           "what's the date in 2 weeks" / "what date is 45 days from today"
  days until a date             "how many days until Christmas" / "until March 14"
  clock time + duration         "leaves at 2:45 PM and takes 1 hour 50 minutes, what time does it arrive"
"""
from __future__ import annotations

import datetime as dt
import re

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
          "december"]
WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                    "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
WORDS |= {"a": 1, "an": 1, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "ninety": 90, "hundred": 100}
NUM = r"(\d+|" + "|".join(sorted(WORDS, key=len, reverse=True)) + r")"
HOLIDAYS = {"christmas": (12, 25), "christmas eve": (12, 24), "new year's eve": (12, 31), "new years eve": (12, 31),
            "new year's day": (1, 1), "new year": (1, 1), "halloween": (10, 31), "valentine's day": (2, 14),
            "independence day": (7, 4), "the fourth of july": (7, 4)}


def _n(s: str) -> int:
    return int(s) if s.isdigit() else WORDS[s.lower()]


def _span(n: int, unit: str) -> int:
    return n * 7 if unit.startswith("week") else n


def _fmt(d: dt.date) -> str:
    return f"{DAYS[d.weekday()].title()}, {MONTHS[d.month - 1].title()} {d.day}, {d.year}"


def _real(y: int, mo: int, d: int) -> bool:
    try:
        dt.date(y, mo, d)
        return True
    except ValueError:
        return False


_LEAVE_Q = re.compile(r"\b(?:when|what time)\b[^.?!]*\b(?:leave|depart|start|set off|head out|get going|begin|go)\b", re.I)
_ARRIVE_AT = re.compile(r"\b(?:arrive|get there|be there|be at|reach|due|need to be|have to be|must be)\b", re.I)


def _clock(t: dt.datetime) -> str:
    return t.strftime("%-I:%M %p")


_WD_PLUS = re.compile(r"\b(?:if )?today(?:'s| is) (" + "|".join(DAYS) + r")\b.{0,40}?\b(?:in|after) " + NUM +
                      r" (days?|weeks?)\b", re.I)
_DAY_IN = re.compile(r"\bwhat (?:day|weekday)(?: of the week)? (?:will it be|is it|would it be|will be|is)\b.{0,15}?"
                     r"\b(?:in|after) " + NUM + r" (days?|weeks?)\b|\b" + NUM + r" (days?|weeks?) from (?:now|today)\b"
                     r".{0,30}\bwhat day\b|\bwhat day\b.{0,30}\b" + NUM + r" (days?|weeks?) from (?:now|today)\b", re.I)
_DATE_IN = re.compile(r"\bwhat(?:'s| is| will be| will) the date\b.{0,20}?\b(?:in|after) " + NUM + r" (days?|weeks?)\b|"
                      r"\bwhat date (?:is|will it be|would it be)\b.{0,10}?\b" + NUM + r" (days?|weeks?) from (?:now|today)\b",
                      re.I)
_UNTIL = re.compile(r"\bhow many (?:days|weeks) (?:until|till|til|to|before) (?:the )?(?:(" + "|".join(MONTHS) +
                    r") (\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?|(" + "|".join(re.escape(h) for h in sorted(HOLIDAYS, key=len, reverse=True))
                    + r"))\b", re.I)
_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?(?=[\s,.?]|$)", re.I)
_DUR = re.compile(r"\b(?:" + NUM + r" (?:hours?|hrs?))?(?:,? (?:and )?)?(?:" + NUM + r" (?:minutes?|mins?))?\b", re.I)
_TIME_Q = re.compile(r"\b(?:what time|when (?:will|does|do|would)|arrive|get there|finish|be done|end)\b", re.I)


def answer(text: str, today: dt.date | None = None) -> str | None:
    """The exact answer as a short fact, or None if this isn't a date/time sum. Never raises: a question it cannot work out gets no note (11-17 review)."""
    try:
        return _answer(text, today)
    except (ValueError, KeyError, OverflowError):
        return None


def _answer(text: str, today: dt.date | None = None) -> str | None:
    t = text or ""
    today = today or dt.date.today()
    if (m := _WD_PLUS.search(t)):
        start, n, unit = DAYS.index(m.group(1).lower()), _n(m.group(2)), m.group(3)
        days = _span(n, unit)
        return f"{m.group(1).title()} + {days} days = {DAYS[(start + days) % 7].title()}"
    if (m := _DAY_IN.search(t)):
        g = [x for x in m.groups() if x]
        days = _span(_n(g[0]), g[1])
        d = today + dt.timedelta(days=days)
        return f"today is {_fmt(today)}; in {days} days it will be {_fmt(d)}"
    if (m := _DATE_IN.search(t)):
        g = [x for x in m.groups() if x]
        days = _span(_n(g[0]), g[1])
        return f"today is {_fmt(today)}; {days} days from today is {_fmt(today + dt.timedelta(days=days))}"
    if (m := _UNTIL.search(t)):
        year = None
        if m.group(4):
            mo, day = HOLIDAYS[m.group(4).lower()]
            name = m.group(4)
        else:
            mo, day, name = MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)), f"{m.group(1).title()} {m.group(2)}"
            year = int(m.group(3)) if m.group(3) else None
        if (mo, day) == (2, 29) and year is None:           # only in leap years: say which one, never guess
            y = today.year
            while not _real(y, 2, 29) or dt.date(y, 2, 29) < today:
                y += 1
            year = y
        if year is not None and not _real(year, mo, day):
            return f"{name}{', ' + str(year) if m.group(3) else ''} is not a real date"
        if not _real(today.year, mo, day) and year is None:
            return f"{name} is not a real date"
        if year is not None:
            target = dt.date(year, mo, day)
        else:
            target = dt.date(today.year, mo, day)
            if target < today:
                target = dt.date(today.year + 1, mo, day)
        n = (target - today).days
        return f"today is {_fmt(today)}; {name} is {_fmt(target)}, " + (f"{n} days away" if n >= 0 else f"{-n} days ago")
    if _TIME_Q.search(t):
        times = [m for m in _TIME.finditer(t) if m.group(2) or m.group(3)]   # "2:45" or "3 pm", not bare numbers
        durs = [m for m in _DUR.finditer(t) if m.group(1) or m.group(2)]
        if len(times) == 1 and durs:
            m, d = times[0], durs[0]
            h, mi = int(m.group(1)), int(m.group(2) or 0)
            ap = (m.group(3) or "").lower().replace(".", "")
            if ap == "pm" and h < 12:
                h += 12
            if ap == "am" and h == 12:
                h = 0
            if h > 23 or mi > 59:
                return None
            hours, mins = _n(d.group(1)) if d.group(1) else 0, _n(d.group(2)) if d.group(2) else 0
            start = dt.datetime(2000, 1, 1, h, mi)
            span = " and ".join(x for x in (f"{hours} hour{'s' * (hours != 1)}" if hours else "",
                                             f"{mins} minute{'s' * (mins != 1)}" if mins else "") if x)
            if _LEAVE_Q.search(t) and _ARRIVE_AT.search(t):       # "I need to arrive at 5:30 and it takes 2 h 40: when do I leave?" -> subtract
                end = start - dt.timedelta(hours=hours, minutes=mins)
                prev = " the day before" if end.date() < start.date() else ""
                return f"{_clock(start)} − {span} = {_clock(end)}{prev}" + ("" if ap else " (am/pm not given)")
            end = start + dt.timedelta(hours=hours, minutes=mins)
            nextday = " the next day" if end.date() > start.date() else ""
            return f"{_clock(start)} + {span} = {_clock(end)}{nextday}" + ("" if ap else " (am/pm not given)")
    return None


def note(text: str, today: dt.date | None = None) -> str:
    a = answer(text, today)
    return f"[Date check, worked out exactly: {a}. I use this result.]" if a else ""
