"""Orchestrator step 2.6b: the controls the owner's Echo Evolve screens may use, as ONE short whitelist (directive Stage 2.6; plan in docs/evolve/STAGE2_6_DASHBOARD_PLAN.md section 4).

STATUS: written and tested, but NOT reachable yet. The route from a screen runs through the guarded evolve/control.py; adding the six `orch_*` operations there is a guarded edit that
needs `security-rebaseline` with the owner's PIN, typed by him (never by me). The ready-to-apply change is docs/evolve/STAGED_2_6b_control.patch. Until then nothing calls this module.

Rules (all enforced here, each with a test):
  * only these operations; anything else is refused; every number must be a real whole number (no true/false, no text)
  * a module can be set active / background / dormant / maintenance, NEVER quarantined (that stays with the supervisor and recovery, see registry.set_state)
  * live-core modules are observed, not controlled (registry.set_state refuses); a suspended Evolve freezes states and queueing (registry/gate refuse)
  * turning the engine on lets the 5-minute timer (orchestrator/schedule.py, step 2.7) file and run its few routine no-model checks; it never starts a model task by itself
  * every change is written to the audit chain by the functions called here; nothing returns conversation or memory text
"""
from __future__ import annotations

from .. import audit
from . import feedback, registry, tasks

ACTOR = "owner:plugin"
STATES = ("active", "background", "dormant", "maintenance")
OPS = ("orch_engine", "orch_module", "orch_dismiss", "orch_dismiss_gap", "orch_queue_gap", "orch_review", "peer_switch")


def _id(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 < v < 10**9 else None


def one(a: object) -> dict:
    """Do one whitelisted control. Never raises."""
    op = a.get("op") if isinstance(a, dict) else None
    if op not in OPS:
        return {"op": str(op)[:30], "ok": False, "why": "not allowed"}
    try:
        if op == "orch_engine":
            if not isinstance(a.get("on"), bool):
                return {"op": op, "ok": False, "why": "on must be true or false"}
            r = tasks.set_engine(a["on"], by=ACTOR)
            if r.get("ok") and a["on"]:
                r["note"] = "The engine is on: the 5-minute timer now files its few routine checks and runs them (it never starts a model task by itself)."
            return {"op": op, **r}
        if op == "peer_switch":                                                  # the Peer listener's on/off (evolve/peer.py); replies still need the owner's PIN
            if not isinstance(a.get("on"), bool):
                return {"op": op, "ok": False, "why": "on must be true or false"}
            from .. import peer
            return {"op": op, **peer.set_enabled(a["on"], ACTOR)}
        if op == "orch_module":
            m, s = a.get("module"), a.get("state")
            if not isinstance(m, str) or not 0 < len(m) <= 40 or s not in STATES:
                return {"op": op, "ok": False, "why": "module and one of: " + ", ".join(STATES)}
            return {"op": op, **registry.set_state(m, s, "set from the Orchestrator screen", ACTOR)}
        if op == "orch_review":
            r = feedback.analyze()
            f = r.get("findings") if isinstance(r, dict) else 0              # analyze reports a count (older shapes a list): keep only a number
            return {"op": op, "ok": True, "findings": f if isinstance(f, int) and not isinstance(f, bool) else len(f) if isinstance(f, list) else 0}
        fid = _id(a.get("id"))
        if fid is None:
            return {"op": op, "ok": False, "why": "id must be a whole number"}
        if op == "orch_dismiss":
            return {"op": op, "ok": feedback.dismiss(fid, ACTOR)}
        if op == "orch_dismiss_gap":
            ok = feedback.dismiss_gap(fid)
            if ok:
                audit.log("orchestrator.gap_dismissed", actor=ACTOR, gap=fid)
            return {"op": op, "ok": ok}
        return {"op": op, **feedback.queue_gap(fid, ACTOR)}                    # orch_queue_gap
    except Exception as e:  # noqa: BLE001
        return {"op": op, "ok": False, "why": "That didn't work (" + type(e).__name__ + ")."}
