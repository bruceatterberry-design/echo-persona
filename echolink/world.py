"""Data for the app's Memories, Discoveries, Notifications and Echo's World menus. READ-ONLY views of what Echo already has.

Nothing here stores anything new. Memories come from Echo's core, dream proposals from the Dream Bridge's own database,
goals from the core, weather and photos from the same code that feeds the side window. The only write is Approve / Reject
on a dream proposal, which goes through the Dream Bridge's own decision endpoint (it applies the owner's rules), never straight to a database.
Every function takes its sources as arguments so it can be tested without a running Echo.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import httpx

CORE = "http://127.0.0.1:8765"
BRIDGE = "http://127.0.0.1:47803"
PROPOSALS = Path(__file__).resolve().parents[1] / "data" / "dream-bridge" / "proposals.sqlite"


def _clip(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def memories(all_memories: list[dict], q: str = "", limit: int = 30) -> list[dict]:
    """Newest first; q = every word must appear. Only what Echo says is visible (hidden ones are never listed)."""
    words = [w for w in (q or "").lower().split() if w][:8]
    out = []
    for m in sorted(all_memories, key=lambda m: m.get("updated") or m.get("created") or 0, reverse=True):
        if m.get("hidden") or m.get("kind") == "knowledge":
            continue
        text = str(m.get("content") or "")
        hay = (text + " " + str(m.get("people") or "") + " " + str(m.get("place") or "")).lower()
        if all(w in hay for w in words):
            out.append({"id": m.get("id"), "text": _clip(text, 400), "kind": m.get("kind"), "status": m.get("status"),
                        "when": m.get("when_text") or m.get("year") or "", "people": m.get("people") or "", "place": m.get("place") or ""})
        if len(out) >= max(1, min(limit, 100)):
            break
    return out


def _rows(db: Path, sql: str, args: tuple = ()) -> list[dict]:
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, args)]
        finally:
            con.close()
    except sqlite3.Error:
        return []


def discoveries(db: Path | None = None) -> dict:
    """What Echo learned while dreaming: proposals waiting for a decision, and the lessons and links already applied."""
    db = db or PROPOSALS
    pend = _rows(db, "SELECT proposal_id, kind, proposed_change, reason, weighted, protected, received FROM proposals "
                     "WHERE status='pending' ORDER BY received DESC LIMIT 40")
    held = {r["proposal_id"]: r["findings"] for r in _rows(db, "SELECT proposal_id, findings FROM lean_flags")}
    done = _rows(db, "SELECT proposal_id, kind, proposed_change, status, decided_by, decided FROM proposals "
                     "WHERE status IN ('applied','approved') ORDER BY decided DESC LIMIT 15")
    return {
        "pending": [{"id": r["proposal_id"], "kind": r["kind"], "text": _clip(r["proposed_change"], 300), "why": _clip(r["reason"] or "", 300),
                     "protected": bool(r["protected"]), "held": held.get(r["proposal_id"], "")} for r in pend],
        "learned": [{"id": r["proposal_id"], "kind": r["kind"], "text": _clip(r["proposed_change"], 240), "by": r["decided_by"] or "", "at": r["decided"]}
                    for r in done],
    }


def _bridge_token() -> str:
    """The Dream Bridge's control token (a 0600 file the bridge made); needed for approving dreams (11-17 review). Empty if the bridge has not made one yet."""
    import os
    from pathlib import Path
    root = Path(os.environ.get("DREAM_BRIDGE_DATA") or (Path(__file__).resolve().parents[1] / "data" / "dream"))
    try:
        return (root / "control.token").read_text().strip()
    except OSError:
        return ""


def decide(pid: str, decision: str, post=None, note: str = "decided on the tablet") -> dict:
    """Approve or reject through the Dream Bridge (its rules apply: overflow, insight slots, protected kinds)."""
    if decision not in ("approve", "reject") or not pid or len(pid) > 80 or "/" in pid:
        raise ValueError("bad decision")
    post = post or httpx.post
    r = post(f"{BRIDGE}/dreams/{pid}/{decision}", params={"note": note}, timeout=20, headers={"X-Bridge-Token": _bridge_token()})
    if getattr(r, "status_code", 200) >= 400:
        raise ValueError(f"the Dream Bridge refused ({r.status_code})")
    return r.json()


CLEARED = Path(__file__).resolve().parents[1] / "data" / "echolink" / "notifications_cleared.json"


def cleared_ids(user: str, path: Path | None = None) -> set[str]:
    try:
        return set(json.loads((path or CLEARED).read_text()).get(user, []))
    except (OSError, ValueError):
        return set()


def clear_all(user: str, current_ids: list[str], path: Path | None = None) -> int:
    """'Clear notifications': hide what is showing now. Only hides the notice: a dream still waits in Discoveries, a goal stays open.
    Things that come up later appear as normal. Ids that no longer exist are dropped so the file stays small."""
    path = path or CLEARED
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = {}
    data[user] = sorted(set(current_ids))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)
    return len(current_ids)


def notifications(user: str, disc: dict, goals: list[dict], now: float | None = None, cleared: set[str] | None = None) -> dict:
    """One feed of what needs this person. Newest or most important first. `cleared` = ids the person has cleared."""
    items = []
    if user == "owner":
        for p in disc.get("pending", [])[:20]:
            items.append({"kind": "held" if p["held"] else "approval", "id": p["id"], "title": "Lean check held this for you" if p["held"] else "A dream waits for your OK",
                          "detail": _clip(p["text"] + (f" ({p['held']})" if p["held"] else ""), 200), "to": "Discoveries"})
    for g in goals[:10]:
        if g.get("status") == "open" and g.get("who") in (user, "someone"):
            items.append({"kind": "goal", "id": f"goal:{g.get('id')}", "title": "Keeping in mind", "detail": _clip(g.get("phrase", ""), 160), "to": "Echo's World"})
    items = [i for i in items if i["id"] not in (cleared or set())]
    return {"count": len(items), "items": items, "at": now or time.time()}


def world(weather: dict | None, photos: dict | None, goals: list[dict], user: str, tower: str = "unknown") -> dict:
    return {"weather": weather or {}, "photos": (photos or {}).get("items", [])[:8],
            "keeping": [{"id": g.get("id"), "kind": g.get("kind"), "text": _clip(g.get("phrase", ""), 120), "who": g.get("who")}
                        for g in goals if g.get("status") == "open" and g.get("who") in (user, "someone")][:12],
            "state": {"tower": tower}}
