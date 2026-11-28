"""Echo-side view of the Mesh workers (Phase 4). The Mesh coordinator already does discovery (enrol + pairing), health (heartbeats with load),
dispatch, timeouts, retries and job history; this module only READS it and answers three questions for Echo and the Evolve screen:
  * who is there and healthy right now, with which models, GPU and load  (status())
  * which worker suits a kind of side-task                               (pick())
  * what the last jobs were: which worker and model answered, how long  (history())
Rules: never raises; every call has a short timeout; nothing here is on the reply path; the Mac needs none of it. Local token only, localhost admin address.
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _cfg(root: Path) -> dict:
    try:
        return json.loads((root / "config" / "workers.json").read_text())
    except (OSError, ValueError):
        return {"routes": {}, "never": [], "stale_after_s": 90}


def _mesh_cfg(root: Path) -> tuple[str, str]:
    try:
        c = json.loads((root / "config" / "meshoffload.json").read_text())
    except (OSError, ValueError):
        c = {}
    token = ""
    try:
        token = Path(os.path.expanduser("~/.echo-mesh/admin.token")).read_text().strip()
    except OSError:
        pass
    return c.get("admin", "http://127.0.0.1:47830"), token


def _get(url: str, token: str, timeout: float = 2.0):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def _norm(n: dict, stale: float, never: set[str]) -> dict:
    inv = n.get("inventory") or {}
    models = (inv.get("ollama") or {}).get("models") or []
    gpus = [f"{g.get('name')} {g.get('vram', '')}".strip() for g in inv.get("gpus") or []]
    load = n.get("load") or {}
    seen = n.get("last_seen_s")
    online = bool(n.get("online")) and (seen is None or seen < stale)
    name = str(n.get("name", ""))
    return {"id": n.get("id"), "name": name, "type": n.get("node_type"), "online": online, "last_seen_s": seen, "os": inv.get("os"), "gpus": gpus or None,
            "models": models, "ram_gb": round((inv.get("ram_bytes") or 0) / 1e9, 1) or None, "cpu_pct": load.get("cpu_pct"),
            "taking_work": (load.get("governor") or {}).get("taking_work"), "off_limits": name.lower() in never}


def status(root: Path = ROOT, fetch=_get) -> dict:
    """{"reachable": bool, "workers": [...], "jobs": {...}}. reachable False = the Mesh coordinator did not answer: Echo carries on alone."""
    cfg = _cfg(root)
    admin, token = _mesh_cfg(root)
    try:
        st = fetch(admin + "/status", token)
    except Exception as e:  # noqa: BLE001
        return {"reachable": False, "why": type(e).__name__, "workers": [], "jobs": {}}
    never = {x.lower() for x in cfg.get("never", [])}
    seen_machines, workers = set(), []
    for n in st.get("nodes", []):
        if n.get("status") == "revoked":                   # removed from the Mesh (a duplicate enrolment, a retired install): not a worker any more
            continue
        w = _norm(n, float(cfg.get("stale_after_s", 90)), never)
        mid = (n.get("inventory") or {}).get("machine_id") or w["id"]
        w["same_machine_as"] = None
        if mid in seen_machines:                           # the tower is enrolled twice (two node names for one PC): count it once
            w["same_machine_as"] = "duplicate enrolment"
        seen_machines.add(mid)
        workers.append(w)
    return {"reachable": True, "workers": workers, "jobs": st.get("jobs", {})}


def pick(kind: str, root: Path = ROOT, fetch=_get, need_model: str | None = None) -> dict | None:
    """The best ONLINE worker for this kind of side-task (config routes order), or None. Never returns an off-limits worker."""
    st = status(root, fetch)
    if not st["reachable"]:
        return None
    routes = [r.lower() for r in _cfg(root).get("routes", {}).get(kind, [])]
    ok = [w for w in st["workers"] if w["online"] and not w["off_limits"] and w["taking_work"] is not False and not w["same_machine_as"]
          and (need_model is None or need_model in w["models"])]
    ok.sort(key=lambda w: routes.index(w["name"].lower()) if w["name"].lower() in routes else 99)
    return next((w for w in ok if w["name"].lower() in routes), None)


def history(root: Path = ROOT, fetch=_get, n: int = 10) -> list[dict]:
    admin, token = _mesh_cfg(root)
    try:
        jobs = fetch(admin + "/jobs", token)
    except Exception:  # noqa: BLE001
        return []
    names = {w["id"]: w["name"] for w in status(root, fetch).get("workers", [])}
    out = []
    for j in (jobs if isinstance(jobs, list) else [])[:n]:
        fin, cre = j.get("finished"), j.get("created")
        out.append({"id": j.get("id"), "project": j.get("project"), "status": j.get("status"), "worker": names.get(j.get("node"), j.get("node")),
                    "seconds": round(fin - cre, 1) if fin and cre else None, "attempts": j.get("attempts")})
    return out
