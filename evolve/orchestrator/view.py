"""The Orchestrator dashboard's data (step 2.6a). READ-ONLY: it gathers what the other orchestrator modules already know into one small dict for the plugin screen. It runs
no model, starts no task, changes no state, and every section is wrapped so one failing probe cannot blank the screen (that section says so instead).
Nothing here contains conversation, memory or question text: counts, ids, module names, task titles (Evolve's own), reasons and numbers only.
`built` states honestly what does not exist yet."""
from __future__ import annotations

import time

from .. import config

CAP_TASKS, CAP_FINDINGS, CAP_GAPS, CAP_WARN, CAP_KINDS = 10, 10, 10, 15, 6


def _safe(fn, *a, **k):
    try:
        return fn(*a, **k)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}"}


def _state_line(engine: dict, res: dict) -> str:
    bits = ["Engine running" if engine.get("running") else "Engine paused"]
    sch = (res.get("snapshot") or {}).get("scheduler") or {}
    if not sch.get("reachable", True):
        bits.append("Echo's core not answering")
    elif sch.get("background") == "waiting":
        bits.append("Echo " + ("in conversation" if (sch.get("reason") or "").startswith("conversation") else f"holding background work ({sch.get('reason')})"))
    elif sch.get("background") == "running":
        bits.append("Echo busy with background work")
    else:
        bits.append("Echo idle")
    b = res.get("budget") or {}
    bits.append("memory " + (b.get("memory") or {}).get("pressure", "unknown"))
    bits.append("Tower online" if (b.get("tower") or {}).get("available") else "Tower unavailable")
    return " · ".join(bits)


def _resources(probes=None) -> dict:
    from . import resources
    snap = resources.snapshot(probes)
    b = resources.budget(snap, cfg=config.load())
    sample = resources.place({"needs_model": True, "prefers": "any", "vram_gb": 6}, b)
    t = snap.get("tower") or {}
    return {"snapshot": {"scheduler": snap.get("scheduler"), "mac": snap.get("mac")},
            "mac": {"free_percent": b["memory"]["free_percent"], "floor_percent": b["memory"]["floor_percent"], "pressure": b["memory"]["pressure"], "total_gb": 16},
            "local": {"available": b["local"]["available"], "why": b["local"]["why"], "resident": b["local"]["resident"], "resident_gb": b["local"]["resident_gb"]},
            "tower": {"available": b["tower"]["available"], "why": b["tower"]["why"], "vram_budget_gb": b["tower"]["vram_budget_gb"], "configured_gb": b["tower"].get("configured_gb"), "bridge_budget_gb": b["tower"].get("bridge_budget_gb"), "limited_by": b["tower"].get("limited_by"), "gpu": b["tower"].get("gpu"), "online": bool(t.get("online"))},
            "degraded": b["degraded"][:CAP_WARN], "sample_placement": {"task": "a 6 GB model task", **sample}, "budget": b}


def _tasks() -> dict:
    from . import feedback, tasks
    s = tasks.summary()
    kinds = [{k: r[k] for k in ("kind", "n", "finished", "fail_share", "median_expected_s", "median_actual_s", "slow_share")} for r in feedback.perf_by_kind()[:CAP_KINDS]]
    from ..social import guard
    recent = []
    for r in s["recent"][:CAP_TASKS]:
        r = dict(r)
        if not guard.outbound(r.get("title") or "", max_len=10**6)[0]:
            r["title"] = "(title withheld: looks private)"           # titles reach the tablet; anything that looks like the loved one's work, contact details, a secret or a path stays home
        recent.append(r)
    return {"engine": s["engine"], "by_status": s["by_status"], "oldest_queued_s": s["oldest_queued_s"], "recent": recent, "latency_by_kind": kinds}


def _reasoning() -> dict:
    from . import reason
    return {"stats": reason.stats(), "roles": reason.role_table()}


def _feedback() -> dict:
    from . import feedback
    r = feedback.report()
    last = feedback.last_review()
    return {"findings": [{k: f[k] for k in ("id", "kind", "subject", "severity", "detail", "status", "seen")} for f in r["findings"][:CAP_FINDINGS]],
            "gaps": [{k: g[k] for k in ("id", "title", "why")} for g in r["gaps"][:CAP_GAPS]], "last_review": last, "reasoning": r["reasoning"]}


def _models() -> dict:
    """The Model Lineage Registry in one small block: how many models, which model fills each role, the Tower's devices. Read-only."""
    from ..models import discover, registry, roles
    t = roles.table()
    return {"summary": registry.summary(), "devices": discover.devices(),
            "roles": {r: {"model": next((a["model_id"] for a in v["assignments"] if a["auto"] and a["rank"] == 0), None), "fallbacks": sum(1 for a in v["assignments"] if a["auto"] and a["rank"] > 0),
                          "manual_rollbacks": sum(1 for a in v["assignments"] if not a["auto"]), "note": v["note"]} for r, v in t.items()}}


def _warnings(reg: dict, res: dict, tk: dict, fb: dict) -> list[dict]:
    w: list[dict] = []
    for m in (reg.get("modules") or []):                # stale/unknown health is shown on the module card, not here: reports only exist while the engine runs probes
        if m.get("health") == "failing":
            w.append({"level": "error", "text": f"{m['name']}: health failing ({m.get('health_note') or 'no detail'})"})
        if m.get("state") == "quarantined":
            w.append({"level": "error", "text": f"{m['name']} is quarantined"})
    if reg.get("cycles"):
        w.append({"level": "error", "text": "dependency cycle in the module map"})
    for d in (res.get("degraded") or []):
        w.append({"level": "warn", "text": d})
    st = (tk.get("by_status") or {})
    if st.get("failed") or st.get("timed_out"):
        w.append({"level": "warn", "text": f"{st.get('failed', 0)} task(s) failed and {st.get('timed_out', 0)} timed out"})
    for f in (fb.get("findings") or []):
        if f["severity"] == "high" and f["status"] in ("open", "proposed"):
            w.append({"level": "error", "text": f["detail"]})
    return w[:CAP_WARN]


def _peer() -> dict:
    from .. import peer
    return peer.summary()


def _scheduled() -> bool:
    try:
        from . import schedule
        return schedule.active()
    except Exception:  # noqa: BLE001
        return False


def _registry_filled() -> bool:
    """True once the Model Lineage Registry has been filled by discovery (the screen then stops listing it as not built)."""
    try:
        from ..models import registry
        return registry.summary()["models"] > 0
    except Exception:  # noqa: BLE001
        return False


def snapshot(probes: dict | None = None) -> dict:
    """The whole Orchestrator screen's data. Never raises."""
    from . import registry
    reg = _safe(registry.snapshot)
    res = _safe(_resources, probes)
    tk = _safe(_tasks)
    rs = _safe(_reasoning)
    fb = _safe(_feedback)
    mdl = _safe(_models)
    eng = (tk.get("engine") if isinstance(tk, dict) and "engine" in tk else None) or {"running": False}
    out = {"modules": [], "by_state": {}, "cycles": [], "missing_dependencies": {}, "recent_changes": []}      # the screen always finds these keys, even when the registry failed
    out.update(reg if isinstance(reg, dict) and "error" not in reg else {"registry_error": (reg or {}).get("error", "unavailable")})
    out.update({"engine": eng, "state_line": _state_line(eng, res) if isinstance(res, dict) and "mac" in res else "Resource view unavailable",
                "models": mdl, "tasks": tk, "resources": {k: v for k, v in res.items() if k not in ("snapshot", "budget")} if isinstance(res, dict) else res, "reasoning": rs, "feedback": fb,
                "warnings": _warnings(out, res if isinstance(res, dict) else {}, tk if isinstance(tk, dict) else {}, fb if isinstance(fb, dict) else {}),
                "built": {"model_lineage_registry": _registry_filled(), "generational_lineage": False, "reply_path_use": False, "engine_scheduled": _scheduled()},
                "peer": _safe(_peer), "generated": round(time.time())})
    return out
