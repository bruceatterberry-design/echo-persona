"""Resource view and budget for the Cognitive Orchestrator (step 2.2). READ-ONLY: it measures, decides whether and where a task MAY run, and never starts anything.

Signals (each probe is injectable and never raises; a probe that fails reports `reachable: False`, which is treated conservatively):
  * Mac memory      kern.memorystatus_level (the same measure core/sched.py uses); machine RAM 16 GB.
  * Scheduler       the live core's GET /api/scheduler (conversation / paused / memory low / a background job running). The engine may run in another
                    process than the core, so it asks the core instead of building a second scheduler. Core unreachable = cannot verify nobody is talking
                    = no local-model work (conversation first), but non-model work is still allowed.
  * Ollama          GET /api/ps: which model is resident and how big (residency is Ollama's; this only reads it).
  * Tower           core/towerstatus.get() (the Bridge), trusted GPU identity from Echo Evolve's own record, VRAM budget 10 GB (the owner, 2026-11-17: the RX 6700 is the 10 GB card).
                    Windows backend, never MLX: this module assigns work to "tower" and says nothing about how the Tower runs it.
Placement never assumes the Tower: offline/untrusted/too small = fall back to the Mac or DEFER with the real reason, never lose the task."""
from __future__ import annotations

import subprocess
import sys
import time

from .. import config, gate

CORE_URL = "http://127.0.0.1:8765"
OLLAMA_URL = "http://127.0.0.1:11434"
MAC_RAM_GB = 16
TOWER_VRAM_GB = 10.0            # decided by the owner; overridable by config tower.vram_gb. The EFFECTIVE budget is the lowest of this, the bridge's own budget and the GPU's total VRAM (the owner, 2026-11-17)
BRIDGE_TIMEOUT_S = 1.5          # how long a status check may wait for the bridge's GPU details (the bridge caches the answer for the next check)
DEFAULT_MIN_FREE = 10           # same default as core/sched.py DEFAULTS["min_free_percent"]
LOW_MARGIN = 10                 # "low" = within this many points above the suspend threshold: heavy local tasks wait


# ---- probes (each returns a dict; none raises) ----
def p_mac() -> dict:
    try:
        v = int(subprocess.run(["sysctl", "-n", "kern.memorystatus_level"], capture_output=True, text=True, timeout=2).stdout.strip())
        return {"reachable": True, "free_percent": v, "total_gb": MAC_RAM_GB}
    except Exception:  # noqa: BLE001
        return {"reachable": False, "free_percent": None, "total_gb": MAC_RAM_GB}


def _get(url: str, timeout: float = 1.5):
    import httpx
    r = httpx.get(url, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _in_core_scheduler() -> dict | None:
    """Inside Echo's core process (core.server is loaded) the scheduler object is right here: ask it directly. Calling the core's own HTTP API from a request the core is
    already serving would make it wait on itself. Outside the core (CLI, timer process) this returns None and the HTTP probe is used."""
    if "core.server" not in sys.modules:
        return None
    try:
        from core import sched
        return sched.SCHED.snapshot()
    except Exception:  # noqa: BLE001
        return None


def p_scheduler() -> dict:
    try:
        d = _in_core_scheduler() or _get(CORE_URL + "/api/scheduler")
        return {"reachable": True, "background": d.get("background"), "reason": d.get("reason"), "running": d.get("running") or [],
                "memory_free_percent": d.get("memory_free_percent"), "min_free_percent": (d.get("settings") or {}).get("min_free_percent", DEFAULT_MIN_FREE),
                "manual_pause": d.get("manual_pause")}
    except Exception as e:  # noqa: BLE001
        return {"reachable": False, "why": f"Echo's core didn't answer ({type(e).__name__})"}


def p_ollama() -> dict:
    try:
        d = _get(OLLAMA_URL + "/api/ps")
        res = [{"name": m.get("name"), "size_gb": round((m.get("size") or 0) / 1e9, 2), "until": m.get("expires_at")} for m in d.get("models", [])]
        return {"reachable": True, "resident": res, "resident_gb": round(sum(m["size_gb"] for m in res), 2)}
    except Exception as e:  # noqa: BLE001
        return {"reachable": False, "resident": [], "resident_gb": 0.0, "why": f"Ollama didn't answer ({type(e).__name__})"}


def _bridge_gpu(timeout: float | None = None) -> dict:
    """The GPU details the bridge reports (budget, total VRAM), or {} if it does not answer within the time limit. Never blocks a status check for longer than `timeout`."""
    import concurrent.futures
    from core import towerstatus
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        m = ex.submit(towerstatus.models).result(timeout=BRIDGE_TIMEOUT_S if timeout is None else timeout)
        return (m.get("gpu") or {}) if m.get("available") else {}
    except Exception:  # noqa: BLE001
        return {}
    finally:
        ex.shutdown(wait=False)


def p_tower() -> dict:
    try:
        from core import towerstatus
        t = towerstatus.get()
        out = {"online": bool(t.get("online")), "reason": t.get("reason") or ""}
    except Exception as e:  # noqa: BLE001
        out = {"online": False, "reason": f"couldn't ask the bridge ({type(e).__name__})"}
    if out["online"]:
        g = _bridge_gpu()
        out["bridge_budget_gb"], out["vram_total_gb"] = g.get("budget_gb"), g.get("vram_total_gb")
    try:
        from .. import dream
        ident = dream.trusted_identity()
        out["trusted_gpu"] = (ident or {}).get("gpu_name")
    except Exception:  # noqa: BLE001
        out["trusted_gpu"] = None
    return out


PROBES = {"mac": p_mac, "scheduler": p_scheduler, "ollama": p_ollama, "tower": p_tower}


def snapshot(probes: dict | None = None) -> dict:
    p = {**PROBES, **(probes or {})}
    out = {"at": round(time.time(), 1)}
    for k, fn in p.items():
        try:
            out[k] = fn()
        except Exception as e:  # noqa: BLE001
            out[k] = {"reachable": False, "online": False, "why": f"probe error ({type(e).__name__})"}
    return out


def tower_budget(cfg: dict | None = None, tow: dict | None = None) -> dict:
    """The VRAM a Tower task may use: the LOWEST of the configured figure (the owner's 10 GB), the bridge's own budget and the GPU's total VRAM. A figure that is missing, zero or not a number is ignored.
    Returns {budget_gb, configured_gb, bridge_budget_gb, vram_total_gb, limited_by}."""
    try:
        configured = float(((cfg if cfg is not None else config.load()).get("tower") or {}).get("vram_gb", TOWER_VRAM_GB))
    except (TypeError, ValueError):
        configured = TOWER_VRAM_GB
    cands = {"config": configured}
    for key, label in (("bridge_budget_gb", "bridge"), ("vram_total_gb", "gpu")):
        try:
            v = float((tow or {}).get(key))
            if v > 0:
                cands[label] = v
        except (TypeError, ValueError):
            pass
    limited_by = min(cands, key=lambda k: cands[k])
    return {"budget_gb": cands[limited_by], "configured_gb": configured, "bridge_budget_gb": cands.get("bridge"), "vram_total_gb": cands.get("gpu"), "limited_by": limited_by}


def tower_vram_gb(cfg: dict | None = None, tow: dict | None = None) -> float:
    return tower_budget(cfg, tow)["budget_gb"]


def budget(snap: dict, cfg: dict | None = None, allowed: bool | None = None) -> dict:
    """What may start right now, from a snapshot. Pure given its arguments."""
    cfg = cfg if cfg is not None else config.load()
    ok_gate = gate.allowed() if allowed is None else allowed
    mac, sch, oll, tow = snap.get("mac", {}), snap.get("scheduler", {}), snap.get("ollama", {}), snap.get("tower", {})
    notes: list[str] = []
    free = sch.get("memory_free_percent") if sch.get("reachable") and sch.get("memory_free_percent") is not None else mac.get("free_percent")
    floor = sch.get("min_free_percent", DEFAULT_MIN_FREE) if sch.get("reachable") else DEFAULT_MIN_FREE
    if free is None:
        pressure = "unknown"
        notes.append("memory pressure couldn't be read")
    elif free <= floor:
        pressure = "critical"
    elif free <= floor + LOW_MARGIN:
        pressure = "low"
    else:
        pressure = "ok"
    # local model slot (one request at a time; the conversation always has priority)
    if not sch.get("reachable"):
        local_ok, local_why = False, "can't verify nobody is talking to Echo (core not answering): no local-model work"
    elif sch.get("background") == "waiting":
        local_ok, local_why = False, f"waiting: {sch.get('reason') or 'conversation'}"
    elif sch.get("background") == "running":
        local_ok, local_why = False, "busy: " + ", ".join(sch.get("running") or ["a background job"])
    elif pressure in ("critical", "unknown"):
        local_ok, local_why = False, "memory pressure " + pressure
    else:
        local_ok, local_why = True, "free"
    if not oll.get("reachable"):
        local_ok, local_why = False, oll.get("why") or "Ollama not answering"
    # Tower slot
    tb = tower_budget(cfg, tow)
    cap = tb["budget_gb"]
    if not (cfg.get("tower") or {}).get("use", True):
        tower_ok, tower_why = False, "Tower use is switched off in the configuration"
    elif not tow.get("online"):
        tower_ok, tower_why = False, "Tower offline: " + (tow.get("reason") or "not answering")
    elif not tow.get("trusted_gpu"):
        tower_ok, tower_why = False, "Tower GPU identity not trusted yet"
    else:
        tower_ok, tower_why = True, f"online ({tow['trusted_gpu']}), {cap:g} GB VRAM budget" + ("" if tb["limited_by"] == "config" else f" (limited by the {'bridge' if tb['limited_by'] == 'bridge' else 'GPU'}; configured {tb['configured_gb']:g} GB)")
    degraded = [w for w in (None if tower_ok else tower_why, None if local_ok else "local model: " + local_why) if w]
    if not ok_gate:
        degraded.insert(0, "Echo Evolve is closed (suspended or supervisor not answering): no new tasks")
    return {"new_tasks_allowed": bool(ok_gate), "gate_open": bool(ok_gate), "memory": {"free_percent": free, "floor_percent": floor, "pressure": pressure},
            "local": {"available": local_ok, "why": local_why, "resident": oll.get("resident", []), "resident_gb": oll.get("resident_gb", 0.0)},
            "tower": {"available": tower_ok, "why": tower_why, "vram_budget_gb": cap, "configured_gb": tb["configured_gb"], "bridge_budget_gb": tb["bridge_budget_gb"], "limited_by": tb["limited_by"], "gpu": tow.get("trusted_gpu")},
            "degraded": degraded, "notes": notes}


def place(task: dict, b: dict) -> dict:
    """Where may this task run? task: {needs_model: bool=True, prefers: local|tower|any='any', vram_gb: float=0, mem_gb: float=0, local_ok: bool=True, tower_ok: bool=True}.
    Returns {where: local|tower|deferred, why, degraded: bool}. Never raises; never loses the task (deferred = try again later)."""
    if not b.get("new_tasks_allowed"):
        return {"where": "deferred", "why": "Echo Evolve is closed; nothing starts", "degraded": True}
    needs_model = task.get("needs_model", True)
    pref, vram, mem = task.get("prefers", "any"), float(task.get("vram_gb") or 0), float(task.get("mem_gb") or 0)
    pressure = b["memory"]["pressure"]
    if not needs_model:
        if pressure == "critical":
            return {"where": "deferred", "why": "memory pressure critical", "degraded": True}
        return {"where": "local", "why": "no model needed", "degraded": False}
    tower_fits = b["tower"]["available"] and vram <= b["tower"]["vram_budget_gb"]
    local_fits = b["local"]["available"] and task.get("local_ok", True) and not (pressure == "low" and mem >= 1.0)
    if vram > b["tower"]["vram_budget_gb"]:
        tower_why = f"needs {vram:g} GB VRAM; the Tower budget is {b['tower']['vram_budget_gb']:g} GB"
    else:
        tower_why = b["tower"]["why"]
    if pref == "tower":
        if tower_fits:
            return {"where": "tower", "why": "preferred and available", "degraded": False}
        if local_fits:
            return {"where": "local", "why": "Tower unavailable (" + tower_why + "); using the Mac", "degraded": True}
    else:
        if local_fits:
            return {"where": "local", "why": "Mac model free", "degraded": False}
        if tower_fits and task.get("tower_ok", True):
            return {"where": "tower", "why": "Mac unavailable (" + b["local"]["why"] + "); using the Tower", "degraded": pref == "local"}
    why = "tower: " + tower_why + "; local: " + (b["local"]["why"] if task.get("local_ok", True) else "task can't run on the Mac")
    return {"where": "deferred", "why": why, "degraded": True}


def current() -> dict:
    s = snapshot()
    return {"snapshot": s, "budget": budget(s)}
