"""Tower jobs for plugins (Creative Studio realistic images, 2026-11-13). A plugin never talks to the Tower: its SCREEN asks the core (core/plugins.py call_tool, tools
"tower_submit" / "tower_poll"), and the core, which alone reaches the Dream Bridge control API, checks everything and does it. Contract: docs/studio/TOWER_CONTRACT_studio_image.md.
Only the capabilities listed in ALLOWED, only for that plugin, only if the Tower really offers the capability right now. Prompts are screened here (no explicit content, nothing
that looks like the loved one's school work) and never logged. Results are checked (JPEG, size cap, SHA-256) before a screen sees them. Small limits keep the GPU for dreams and research."""
from __future__ import annotations

import base64
import hashlib
import re
import threading
import time
import uuid

from core import privacy, towerstatus

ALLOWED = {"creative-studio": {"studio.image"}}
SIZES = (512, 640, 768)
MAX_JPEG = 450_000
MAX_PER_DAY = 40
JOB_TTL = 1800
BLOCK = re.compile(r"\b(?:nude|naked|nsfw|porn\w*|sexual\w*|explicit|erotic\w*|topless|genital\w*|fetish\w*|gore|dismember\w*|beheading)\b", re.I)
_lock = threading.Lock()
_jobs: dict[str, dict] = {}          # job_id -> {pid, capability, at, done}
_days: dict[str, int] = {}


def screen_prompt(text: str) -> str | None:
    """None if the prompt may be sent, else the reason in plain words."""
    t = " ".join((text or "").split())
    if not 3 <= len(t) <= 400:
        return "Describe the picture in 3 to 400 characters."
    if BLOCK.search(t):
        return "I won't make that kind of picture."
    if privacy.is_private(t):
        return "That looks like the loved one's school work, which stays private."
    return None


def offered(capability: str, tower: dict | None = None) -> bool:
    t = tower if tower is not None else towerstatus.get()
    return bool(t.get("online")) and any(c.get("id") == capability for c in t.get("capabilities") or [])


def image_models(models: dict | None = None) -> list[dict]:
    """The image models the Tower says it has (contract v1.1: hub.models entries with kind "image"), default first."""
    m = models if models is not None else towerstatus.models()
    out = [{"name": str(x.get("name", ""))[:120], "default": bool(x.get("default")), "size_gb": x.get("size_gb"), "sizes": [z for z in (x.get("sizes") or []) if z in SIZES]}
           for x in (m.get("models") or []) if isinstance(x, dict) and x.get("kind") == "image" and x.get("name")]
    return sorted(out, key=lambda x: not x["default"])


def submit(pid: str, capability: str, args: dict, post=None, now: float | None = None, tower: dict | None = None, models: dict | None = None) -> dict:
    now = now or time.time()
    if capability not in ALLOWED.get(pid, ()):
        return {"ok": False, "why": "This plugin may not use that Tower ability."}
    if args.get("list"):          # the screen asks which image models the Tower has (no job is made)
        return {"ok": True, "offered": offered(capability, tower), "models": image_models(models)}
    if not offered(capability, tower):
        return {"ok": False, "why": "The Tower isn't offering image generation right now.", "reason_code": "not_offered"}
    prompt = " ".join(str(args.get("prompt", "")).split())
    if (why := screen_prompt(prompt)):
        return {"ok": False, "why": why}
    try:
        w, h = int(args.get("width", 512)), int(args.get("height", 512))
        steps = args.get("steps")
        steps = max(1, min(30, int(steps))) if steps is not None else None
        seed = args.get("seed")
        seed = int(seed) % (2 ** 31) if seed not in (None, "") else None
    except (TypeError, ValueError):
        return {"ok": False, "why": "Bad size, steps or seed."}
    if w not in SIZES or h not in SIZES:
        return {"ok": False, "why": f"Sizes are {', '.join(map(str, SIZES))}."}
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    with _lock:
        for j in [k for k, v in _jobs.items() if now - v["at"] > JOB_TTL]:
            _jobs.pop(j, None)
        if any(v["pid"] == pid and not v["done"] for v in _jobs.values()):
            return {"ok": False, "why": "One picture at a time: the last one is still being made."}
        if _days.get(day, 0) >= MAX_PER_DAY:
            return {"ok": False, "why": f"That's {MAX_PER_DAY} pictures today; the Tower needs time for its other work."}
    job = str(uuid.uuid4())
    inp = {"prompt": prompt, "width": w, "height": h}
    neg = " ".join(str(args.get("negative", "")).split())[:200]
    if neg and not BLOCK.search(neg):
        inp["negative"] = neg
    if steps is not None:
        inp["steps"] = steps
    if seed is not None:
        inp["seed"] = seed
    want = str(args.get("model") or "").strip()[:120]
    if want:                      # the Tower switches to this image model for the job (contract v1.1); only a model the Tower itself listed
        if want not in {m["name"] for m in image_models(models)}:
            return {"ok": False, "why": "The Tower doesn't have that image model."}
        inp["model"] = want
    try:
        r = (post or towerstatus._post)({"op": "submit", "job_id": job, "capability": capability, "input": inp}, 8)
    except Exception:  # noqa: BLE001
        return {"ok": False, "why": "The Tower couldn't be reached.", "reason_code": "offline"}
    if r.get("status") != "ok" or r.get("state") not in ("queued", "running", "done"):
        code = str(r.get("reason_code") or r.get("state") or r.get("status") or "")[:40]
        return {"ok": False, "why": "The Tower is busy with something else right now; try again in a minute." if code == "busy" else towerstatus.explain(r), "reason_code": code}
    with _lock:
        _jobs[job] = {"pid": pid, "capability": capability, "at": now, "done": False}
        _days.clear() if day not in _days else None
        _days[day] = _days.get(day, 0) + 1
    return {"ok": True, "job_id": job, "state": r["state"]}


def poll(pid: str, job_id: str, post=None) -> dict:
    with _lock:
        j = _jobs.get(str(job_id))
    if not j or j["pid"] != pid:
        return {"ok": False, "why": "No such picture job."}
    post = post or towerstatus._post
    try:
        s = post({"op": "status", "job_id": job_id}, 5)
    except Exception:  # noqa: BLE001
        return {"ok": True, "state": "waiting", "note": "The Tower didn't answer just now; still trying."}
    st = s.get("state")
    if st in ("queued", "running"):
        return {"ok": True, "state": st, "progress": s.get("progress")}
    if st != "done":
        with _lock:
            j["done"] = True
        code = str(s.get("reason_code") or st or s.get("status") or "")[:40]
        return {"ok": False, "state": "failed", "reason_code": code, "why": {"busy": "The Tower needed its graphics card for something else. Try again in a minute.", "timeout": "The picture took too long.",
                                                                                "size_not_supported": "The Tower's model can't make that size."}.get(code, "The Tower couldn't make the picture.")}
    try:
        r = post({"op": "result", "job_id": job_id}, 8)
        res = r.get("result") or {}
        raw = base64.b64decode(res.get("image_b64", ""), validate=True)
    except Exception:  # noqa: BLE001
        return {"ok": False, "state": "failed", "why": "The picture didn't come through."}
    if not raw.startswith(b"\xff\xd8\xff") or len(raw) > MAX_JPEG or hashlib.sha256(raw).hexdigest() != res.get("sha256"):
        with _lock:
            j["done"] = True
        return {"ok": False, "state": "failed", "why": "The picture that came back wasn't valid, so I'm not showing it."}
    with _lock:
        j["done"] = True
    try:
        post({"op": "cancel", "job_id": job_id}, 5)          # contract: cancel on a finished job deletes it from the Tower
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "state": "done", "image": "data:image/jpeg;base64," + base64.b64encode(raw).decode(), "bytes": len(raw),
            "meta": {k: res.get(k) for k in ("model", "runtime_s", "seed", "steps", "width", "height")}}
