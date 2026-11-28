"""Changes asked for by the Echo Evolve plugin's OWN screens (never by a message to Echo): a short whitelist of low-risk tunables. Anything else is refused.
Reached only through core/plugins.py call_tool (the screens' route, which needs the x-echo-admin header), exactly like the Knowledge Vault's changes."""
from __future__ import annotations

import json

from . import audit, config, paths, timer


def apply(actions: list) -> list[dict]:
    out = []
    for a in actions[:5]:
        op = a.get("op") if isinstance(a, dict) else None
        if op == "dream_timer":
            try:
                every = int(a.get("every_minutes", timer.settings()["every_minutes"]))
                if not timer.MIN_EVERY <= every <= timer.MAX_EVERY:
                    raise ValueError
                en = bool(a.get("enabled"))
            except (TypeError, ValueError):
                out.append({"op": op, "ok": False, "why": f"every_minutes must be {timer.MIN_EVERY}-{timer.MAX_EVERY}"})
                continue
            try:
                raw = json.loads(paths.CONFIG.read_text())
                raw = raw if isinstance(raw, dict) else {}
            except (OSError, ValueError):
                raw = {}
            raw["dream_sync"] = {"enabled": en, "every_minutes": every}
            paths.CONFIG.parent.mkdir(parents=True, exist_ok=True)
            paths.CONFIG.write_text(json.dumps(raw, indent=2) + "\n")
            audit.log("timer.changed", actor="owner:plugin", enabled=en, every_minutes=every)
            out.append({"op": op, "ok": True, "settings": timer.settings()})
        elif op == "sync_now":
            from . import dream
            rep = dream.sync()
            audit.log("timer.sync_now", actor="owner:plugin", tower=rep.get("tower"))
            out.append({"op": op, "ok": True, "tower": rep.get("tower"), "note": rep.get("why") or rep.get("skipped") or ""})
        elif isinstance(op, str) and op.startswith(("orch_", "peer_")):      # Orchestrator + Peer-switch controls (step 2.6b): one short whitelist in evolve/orchestrator/actions.py
            from .orchestrator import actions
            out.append(actions.one(a))
        else:
            out.append({"op": str(op)[:30], "ok": False, "why": "not allowed"})
    return out
