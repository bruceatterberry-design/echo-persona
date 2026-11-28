"""Per-provider daily budgets and availability. Counts live in evolve.sqlite. Budgets are tunable limits (config providers.<id>.daily_calls); a provider
with 3 failures in a row is paused for 10 minutes (circuit breaker) so a dead service isn't hammered."""
from __future__ import annotations

import time

from evolve import store

BREAK_AFTER, BREAK_S = 3, 600


def _day() -> str:
    return time.strftime("%Y-%m-%d")


def used(provider: str) -> dict:
    with store.conn() as c:
        r = c.execute("SELECT calls, fails FROM usage WHERE day=? AND provider=?", (_day(), provider)).fetchone()
    return {"calls": r["calls"], "fails": r["fails"]} if r else {"calls": 0, "fails": 0}


def paused_for(provider: str, now: float | None = None) -> int:
    now = now or time.time()
    with store.conn() as c:
        rows = c.execute("SELECT t, ok FROM calls WHERE provider=? ORDER BY id DESC LIMIT ?", (provider, BREAK_AFTER)).fetchall()
    if len(rows) == BREAK_AFTER and not any(r["ok"] for r in rows):
        return max(0, int(rows[0]["t"] + BREAK_S - now))
    return 0


def can_call(provider: str, daily_calls: int) -> tuple[bool, str]:
    if daily_calls <= 0:
        return False, "no daily budget set"
    if used(provider)["calls"] >= daily_calls:
        return False, f"daily budget of {daily_calls} calls used"
    if (p := paused_for(provider)):
        return False, f"paused {p} s after repeated failures"
    return True, ""


def record(provider: str, ok: bool, ms: int, chars_out: int, chars_in: int, why: str = "") -> None:
    with store.conn() as c:
        c.execute("INSERT INTO usage (day, provider, calls, fails, chars_out, chars_in) VALUES (?,?,1,?,?,?) ON CONFLICT(day, provider) DO UPDATE SET "
                  "calls=calls+1, fails=fails+?, chars_out=chars_out+?, chars_in=chars_in+?", (_day(), provider, 0 if ok else 1, chars_out, chars_in, 0 if ok else 1, chars_out, chars_in))
        c.execute("INSERT INTO calls (t, provider, ok, ms, why) VALUES (?,?,?,?,?)", (time.time(), provider, 1 if ok else 0, ms, why[:120]))


def availability(provider: str) -> dict:
    with store.conn() as c:
        r = c.execute("SELECT t, ok, ms, why FROM calls WHERE provider=? ORDER BY id DESC LIMIT 1", (provider,)).fetchone()
    return {"last_call": r["t"], "last_ok": bool(r["ok"]), "last_ms": r["ms"], "last_why": r["why"], "paused_s": paused_for(provider)} if r else {"last_call": None}
