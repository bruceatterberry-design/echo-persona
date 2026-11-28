"""Is the Tower there right now, and what can it do? (NewTricks, Bridge rev g, 2026-11-13.)

Everything goes through the Dream Bridge's Mac-only control API: POST 127.0.0.1:47803/newtricks {"op": ...}. The Mac never talks
to the Tower directly and never sends a secret (these requests carry only an op, a job id and an empty input).

  * `get()`     {online, name, capabilities, reason, ...}: `health` decides online (5 s cache, 1.5 s limit, same as before);
                `discover` fills `capabilities` (60 s cache, asked only while online, inside the same 1.5 s budget). The last known
                capability list is kept in memory (`last_capabilities`) so an offline notice can name what became unavailable.
  * `models()`  the Tower's `hub.models` answer (GPU, runtimes, models) for plugins that declare a Tower capability: cached 60 s.
  * `banner()`  the offline notice, built from data, never from a fixed claim.

Nothing here raises: any trouble means "offline" or "unavailable" with the real reason, so a plugin can't pretend a Tower job worked.
"""
from __future__ import annotations

import json
import threading
import time
import uuid

import httpx

URL = "http://127.0.0.1:47803/newtricks"
TTL = 5.0                # health
BUDGET = 1.5             # most a status check may block (health + discover together)
CAPS_TTL = 60.0          # discover
MODELS_TTL = 60.0        # hub.models, when it worked
MODELS_FAIL_TTL = 15.0   # …and when it did not (so a Tower that just woke isn't ignored for a whole minute)
MODELS_TIMEOUT = 6.0     # the plugin's own limit is 30 s; this adds at most 6 (the owner raised it from 4, 2026-11-13)
MAX_RESULT = 20_000      # the contract says a hub.models result is at most 16 KB
CAP_KEYS = ("id", "plugin", "label", "vram_gb", "max_runtime_s", "idempotent", "sync")

_lock = threading.RLock()
_cache: dict = {"at": 0.0, "v": None}
_caps: dict = {"at": -1e9, "list": []}       # discover result and when it was asked
_last: list = []                             # last non-empty capability list ever seen, kept after the Tower goes away
_models: dict = {"at": -1e9, "ttl": 0.0, "v": None}


def _post(payload: dict, timeout: float) -> dict:
    r = httpx.post(URL, json=payload, timeout=timeout)
    v = r.json()
    if not isinstance(v, dict):
        raise ValueError("the bridge's answer wasn't an object")
    return v


def explain(reply: dict) -> str:
    """The real reason a reply wasn't `ok`, in plain words (the bridge's own wording is used when it gives one)."""
    st, code, why = reply.get("status"), str(reply.get("reason_code") or ""), str(reply.get("reason") or "")[:200]
    if code == "offline":
        return "The Tower is offline (it isn't answering the bridge)."
    if code == "not_installed":
        return "This Tower has no NewTricks."
    if st == "busy":
        return "The Tower is busy" + (f" ({code})" if code else "") + (f": {why}" if why else ".")
    return why or f"The Tower said {st or 'nothing'}" + (f" ({code})." if code else ".")


def _clean_caps(raw) -> list[dict]:
    out = []
    for c in (raw if isinstance(raw, list) else [])[:20]:
        if isinstance(c, dict) and str(c.get("label", "")).strip():
            out.append({k: c[k] for k in CAP_KEYS if k in c} | {"label": str(c["label"])[:80]})
    return out


def _discover(post, now: float, t0: float) -> list[dict]:
    """The Tower's capability list. Asked once a minute and only inside what is left of the 1.5 s budget; a failed or skipped
    ask keeps the last answer."""
    with _lock:
        if now - _caps["at"] < CAPS_TTL:
            return list(_caps["list"])
        left = BUDGET - (time.monotonic() - t0)
    if left < 0.2:
        return list(_caps["list"])
    try:
        reply = post({"op": "discover"}, left)
        got = _clean_caps(reply.get("capabilities")) if reply.get("status") == "ok" else None
    except Exception:  # noqa: BLE001
        got = None
    with _lock:
        _caps["at"] = now
        if got is not None:
            _caps["list"] = got
            if got:
                _last[:] = got
        return list(_caps["list"])


def get(now: float | None = None, fetch=None) -> dict:
    """{online, name, capabilities, last_capabilities, reason, reason_code, checked}. `fetch(payload, timeout)` is for tests."""
    now = time.time() if now is None else now
    with _lock:
        if _cache["v"] is not None and now - _cache["at"] < TTL:
            return _cache["v"]
    post = fetch or _post
    t0 = time.monotonic()
    try:
        reply = post({"op": "health"}, BUDGET)
        if not isinstance(reply, dict):
            raise ValueError("no answer")
        err = None
    except Exception as e:  # noqa: BLE001
        reply, err = None, e
    if reply is None:
        v = {"online": False, "name": "", "capabilities": [], "reason": f"The bridge isn't answering ({type(err).__name__}).", "reason_code": "bridge"}
    elif reply.get("status") == "ok":
        gpu = reply.get("gpu") if isinstance(reply.get("gpu"), dict) else {}
        v = {"online": True, "name": str(gpu.get("name") or "")[:60], "capabilities": _discover(post, now, t0), "reason": "", "reason_code": ""}
    else:
        v = {"online": False, "name": "", "capabilities": [], "reason": explain(reply), "reason_code": str(reply.get("reason_code") or reply.get("status") or "offline")}
    v["last_capabilities"] = [c["label"] for c in (v["capabilities"] or _last)]
    v["checked"] = now
    with _lock:
        _cache.update(at=now, v=v)
    return v


def models(now: float | None = None, post=None) -> dict:
    """What the Tower's models and GPU look like, for a plugin that declared a Tower capability: the `hub.models` result with
    `available: True`, or `{"available": False, "reason": ...}`. `hub.models` is always synchronous (no polling): any answer that
    isn't an immediate `done` is treated as "tower busy". The request carries no secrets: an op, a fresh job id and an empty input."""
    now = time.time() if now is None else now
    with _lock:
        if _models["v"] is not None and now - _models["at"] < _models["ttl"]:
            return dict(_models["v"])
    try:
        r = (post or _post)({"op": "submit", "job_id": str(uuid.uuid4()), "capability": "hub.models", "input": {}}, MODELS_TIMEOUT)
        res = r.get("result")
        if r.get("status") == "ok" and r.get("state") == "done" and isinstance(res, dict) and len(json.dumps(res)) <= MAX_RESULT:
            v, ttl = res | {"available": True}, MODELS_TTL
        elif r.get("status") == "unavailable":
            v, ttl = {"available": False, "reason": explain(r)}, MODELS_FAIL_TTL
        else:
            v, ttl = {"available": False, "reason": "tower busy"}, MODELS_FAIL_TTL
    except Exception:  # noqa: BLE001
        v, ttl = {"available": False, "reason": "The Tower couldn't be reached."}, MODELS_FAIL_TTL
    with _lock:
        _models.update(at=now, ttl=ttl, v=v)
    return dict(v)


def _labels(caps, pick) -> list[str]:
    seen, out = set(), []
    for c in caps:
        lab = str(c.get("label", "")).strip()
        if lab and pick(c) and lab.lower() not in seen:
            seen.add(lab.lower())
            out.append(lab)
    return out


def banner(tower: dict | None, caps: list[dict]) -> str:
    """The notice shown while the Tower is away, three lines: headline / what still works / what is unavailable. Built from
    the plugins' own capability lists (`caps`: {label, where}) and the Tower's last known list, so it only ever names real things.
    Empty when the Tower is online."""
    tower = tower or {}
    if tower.get("online"):
        return ""
    needs = lambda c: "tower" in (c.get("where") or []) and not ({"local", "cloud"} & set(c.get("where") or []))   # noqa: E731
    down = _labels(caps, needs) + [x for x in _labels([{"label": n} for n in tower.get("last_capabilities") or []], lambda c: True)
                                   if x.lower() not in {d.lower() for d in _labels(caps, needs)}]
    works = _labels(caps, lambda c: not needs(c))
    head = "TOWER HAS NO NEWTRICKS" if tower.get("reason_code") == "not_installed" else "TOWER OFFLINE"
    line2 = "Echo is operating locally."
    if works:
        line2 += " Still working: " + ", ".join(works[:4]) + (f" and {len(works) - 4} more." if len(works) > 4 else ".")
    line3 = ("Temporarily unavailable: " + ", ".join(down) + ". They return by themselves when the Tower is back.") if down \
        else "Nothing you have loaded needs the Tower, so nothing is unavailable."
    return "\n".join((head, line2, line3))
