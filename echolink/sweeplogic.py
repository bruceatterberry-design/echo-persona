"""The decisions behind Echo's night security sweep and person tracking (the owner, 2026-11-19), kept apart from the camera so they can be tested.

Rules the owner set: a sweep once an hour from dusk until dawn, every day; track PEOPLE (not cats or raccoons), especially at night; the owner and the loved one are tracked too
(and may get a greeting, echolink/greet.py). Standard library only (scripts/security_sweep.py imports it).
"""
from __future__ import annotations

SWEEP_GAP_S = 55 * 60          # about once an hour: a sweep may start 55 minutes after the last one began
NEAR_HOUSE = {"back door", "treat time", "cats area", "raccoon path", "side yard"}   # a person here is close to the house; the street is just passers-by
FOLLOW_MAX_S = 180             # follow one person at most 3 minutes
FOLLOW_MISSES = 3              # ... and stop after 3 looks with nobody in the picture
MAX_NUDGES = 6                 # per visit: gentle centring, never a chase
EDGE = 0.28                    # the person must be this far from the middle (share of the picture) before the camera is nudged (a wide dead zone: the camera moves less and steadier)


def should_sweep(status: dict, last_sweep: float, now: float, ours_until: float = 0.0) -> tuple[bool, str]:
    """May a sweep start now? Only in the dark, never over an SOS, the white light, or someone else steering the camera (the owner from the Home screen)."""
    if not status.get("dark"):
        return False, "daylight"
    if status.get("sos") or status.get("light"):
        return False, "sos or white light active"
    if status.get("hold") and now > ours_until:
        return False, "someone else is holding the camera"
    if now - last_sweep < SWEEP_GAP_S:
        return False, "swept less than an hour ago"
    return True, "ok"


def should_follow(view: str, dark: bool, in_sweep: bool = False, near: set[str] | frozenset[str] | None = None) -> bool:
    """Follow a person who appears: anywhere near the house at any hour, and on the street only during a night sweep's own look (a passer-by is not followed)."""
    return view in (NEAR_HOUSE if near is None else near) or (dark and in_sweep)      # near: another camera's own list (the patio camera: every view it has is near the house)


def nudge_for(box: tuple[float, float, float, float], width: int, height: int) -> tuple[int, int] | None:
    """(dx, dy) to nudge the camera so the person drifts back toward the middle; None if already central enough.
    Left of the picture -> look left (dx -1); above the middle -> look up (dy +1) (the camera's own convention, see core/watchcontrol.py)."""
    x1, y1, x2, y2 = box
    cx, cy = (x1 + x2) / 2 / width - 0.5, (y1 + y2) / 2 / height - 0.5
    dx = -1 if cx < -EDGE else 1 if cx > EDGE else 0
    dy = 1 if cy < -EDGE else -1 if cy > EDGE else 0
    return (dx, dy) if (dx or dy) else None


def follow_done(misses: int, started: float, now: float) -> bool:
    return misses >= FOLLOW_MISSES or now - started >= FOLLOW_MAX_S


def judge(rows: list[dict], known_people: set[str]) -> str:
    """After a visit, who was it? rows = the identified subjects of the visit's pictures: {"status", "name"}.
    'known' = every person who could be identified is someone the owner has named (family or friend); 'pending' = pictures not looked at yet; 'unknown' = at least one
    person nobody has named (or no face to tell). A stranger the owner marked is 'known' (he said so)."""
    if not rows:
        return "pending"
    people = [r for r in rows]
    if all(r.get("status") in ("named", "stranger") or (r.get("status") == "auto" and r.get("name") in known_people) for r in people):
        return "known"
    return "unknown"


# ---------- gentle, efficient movement (the owner, 2026-11-19: "steady, the most efficient use of movement, don't wear out the mechanism") ----------
def route(views: dict[str, tuple[float, float]], current: str | None = None) -> list[str]:
    """The order to visit the saved views in: ONE pass along the pan axis (left to right or right to left), starting at the end nearest where the camera is now, so there are no
    back-and-forth trips and no long return (the next sweep starts from where this one ended and runs the other way). views: name -> (pan, tilt)."""
    names = sorted(views, key=lambda n: (views[n][0], views[n][1]))
    if names and current in views and abs(views[names[-1]][0] - views[current][0]) < abs(views[names[0]][0] - views[current][0]):
        names.reverse()
    return names


def travel(views: dict[str, tuple[float, float]], order: list[str], start: str | None = None) -> float:
    """Total pan distance of a route (plus a half-weight for tilt), to compare routes."""
    pts = ([views[start]] if start in views else []) + [views[n] for n in order]
    return round(sum(abs(b[0] - a[0]) + 0.5 * abs(b[1] - a[1]) for a, b in zip(pts, pts[1:])), 4)


class NudgeGovernor:
    """Decides whether a wanted nudge is actually made, so the camera never twitches: the same direction must be asked twice in a row (not a one-picture blip), at least MIN_GAP_S apart,
    at most PER_MINUTE a minute and PER_VISIT in one follow. Call allow() every picture; call done() when the nudge was really sent."""
    MIN_GAP_S, AGREE, WINDOW_S, PER_MINUTE, PER_VISIT = 2.5, 2, 8.0, 10, 80

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.last, self.pending, self.times, self.total = 0.0, None, [], 0

    def allow(self, dx: int, dy: int, now: float) -> bool:
        if self.total >= self.PER_VISIT:
            return False
        p = self.pending
        count = p[1] + 1 if p and p[0] == (dx, dy) and now - p[2] <= self.WINDOW_S else 1
        self.pending = ((dx, dy), count, now)
        return count >= self.AGREE and now - self.last >= self.MIN_GAP_S and len([t for t in self.times if now - t < 60]) < self.PER_MINUTE

    def done(self, now: float) -> None:
        self.last, self.pending, self.total = now, None, self.total + 1
        self.times = [t for t in self.times if now - t < 60] + [now]
