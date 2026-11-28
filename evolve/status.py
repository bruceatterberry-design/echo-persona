"""Real status for the dashboard. Every field is read from live state; modules that aren't built say not_built. Never raises."""
from __future__ import annotations

import os
import subprocess
import time

from . import VERSION, audit, config, gate, modules, pin, store

PROVIDERS = [("local-ollama", "Echo's own model (Ollama)", "local"), ("tower", "Tower dream model (Dream Bridge)", "tower"),
             ("claude", "Claude helper (the owner's account)", "cloud")]


def _tower() -> dict:
    try:
        from core import towerstatus
        t = towerstatus.get()
        return {"online": bool(t.get("online")), "reason": t.get("reason") or "", "capabilities": len(t.get("capabilities") or [])}
    except Exception as e:  # noqa: BLE001
        return {"online": False, "reason": f"couldn't ask the bridge ({type(e).__name__})", "capabilities": 0}


def _resources() -> dict:
    out: dict = {}
    try:
        out["load_1m"] = round(os.getloadavg()[0], 2)
    except OSError:
        pass
    try:
        s = subprocess.run(["/usr/sbin/sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, timeout=1).stdout
        out["swap"] = s.strip()
    except Exception:  # noqa: BLE001
        pass
    return out


_k_cache: dict = {"at": 0.0, "v": None}


def _knowledge() -> dict:
    """Graph and working-memory snapshot, cached 10 s so a screen refreshing every few seconds doesn't hammer the databases."""
    if _k_cache["v"] is not None and time.time() - _k_cache["at"] < 10:
        return _k_cache["v"]
    v = _knowledge_now()
    _k_cache.update(at=time.time(), v=v)
    return v


def _knowledge_now() -> dict:
    try:
        from . import graph, working
        g = graph.Graph()
        try:
            return {"graph": g.stats(), "contradictions": len(g.contradictions()), "working": working.snapshot()}
        finally:
            g.close()
    except Exception as e:  # noqa: BLE001
        return {"error": f"memory not readable ({type(e).__name__})"}


_conv_cache: dict = {"at": 0.0, "v": None}


def _conversation() -> dict:
    """Conversation measures (cached 60 s: it reads about 400 turns). Same shape as convo.report()."""
    if time.time() - _conv_cache["at"] < 60 and _conv_cache["v"] is not None:
        return _conv_cache["v"]
    try:
        from . import convo
        v = convo.report()
    except Exception as e:  # noqa: BLE001
        v = {"error": f"conversation log not readable ({type(e).__name__})"}
    _conv_cache.update(at=time.time(), v=v)
    return v


def _providers(cfg: dict) -> list[dict]:
    """Real state of every provider: configured in config, key present, budget used, availability. Nothing is enabled by default."""
    out = []
    try:
        from .social import adapters, budget
        built = adapters.build(cfg["providers"])
    except Exception:  # noqa: BLE001
        built = {}
    seen = set()
    for pid, c in cfg["providers"].items():
        a = built.get(pid)
        ok, why = a.configured() if a else (False, "unknown provider kind")
        u = budget.used(pid)
        out.append({"id": pid, "label": pid, "where": getattr(a, "where", "cloud"), "kind": (c or {}).get("kind", pid), "enabled": bool((c or {}).get("enabled")),
                    "configured": ok, "why": why, "calls_today": u["calls"], "daily_calls": int((c or {}).get("daily_calls", 0)), "availability": budget.availability(pid)})
        seen.add(pid)
    for pid, label, where in PROVIDERS:
        if pid not in seen and pid != "local-ollama":
            out.append({"id": pid, "label": label, "where": where, "enabled": False, "configured": False, "why": "not set up", "calls_today": 0, "daily_calls": 0})
    return out


def _discussions() -> list[dict]:
    try:
        from . import store
        with store.conn() as c:
            return [{"id": r["id"], "created": r["created"], "question": r["question"], "mode": r["mode"], "status": r["status"]}
                    for r in c.execute("SELECT id, created, question, mode, status FROM discussions ORDER BY id DESC LIMIT 5")]
    except Exception:  # noqa: BLE001
        return []


def _dream() -> dict:
    try:
        from . import curiosity, dream, timer
        ident = dream.trusted_identity()
        return {"queue": curiosity.summary(), "identity_trusted": bool(ident), "trusted_gpu": (ident or {}).get("gpu_name"), "last_sync": dream.last_sync(),
                "contract": "docs/evolve/TOWER_CONTRACT_evolve_research.md v1.1", "timer": timer.info()}
    except Exception as e:  # noqa: BLE001
        return {"error": type(e).__name__}


_perf_cache: dict = {"at": 0.0, "v": None}


def _performance() -> dict:
    """Bottleneck diagnosis from the real turn records (cached 60 s)."""
    if _perf_cache["v"] is not None and time.time() - _perf_cache["at"] < 60:
        return _perf_cache["v"]
    try:
        from . import perf
        d = perf.diagnose(perf.load(14))
        v = {k: d.get(k) for k in ("llm_turns", "enough", "first_word_ms", "retrieval_ms", "retrieval_share_of_first_word", "prompt_tokens", "first_word_vs_prompt_tokens", "meaning_search", "findings", "slow_tail")}
    except Exception as e:  # noqa: BLE001
        v = {"error": f"turn records not readable ({type(e).__name__})"}
    _perf_cache.update(at=time.time(), v=v)
    return v


def _optimization() -> dict:
    try:
        from . import lora, snapshots, store, tunables
        with store.conn() as c:
            ex = [{"name": r["name"], "verdict": r["verdict"], "created": r["created"]} for r in c.execute("SELECT name, verdict, created FROM experiments ORDER BY id DESC LIMIT 5")]
            nd = c.execute("SELECT COUNT(*) FROM dependencies").fetchone()[0]
        return {"tunables": {"allowed": {k: {"min": v["min"], "max": v["max"], "why": v["why"], "now": tunables._get(k)} for k, v in tunables.REGISTRY.items()}, "history": tunables.history(5)},
                "snapshots": [{k: s[k] for k in ("id", "label", "created", "git_ref")} for s in snapshots.list_()[:5]], "experiments": ex, "dependencies_reviewed": nd,
                "lora": lora.eligibility()}
    except Exception as e:  # noqa: BLE001
        return {"error": type(e).__name__}


def _supervisor() -> dict:
    try:
        from . import protected, supervisor
        return supervisor.status() | {"violations_now": protected.diff()[:5]}
    except Exception as e:  # noqa: BLE001
        return {"error": type(e).__name__}


def _supervisor_text() -> str:
    s = _supervisor()
    if s.get("error"):
        return "unknown (" + s["error"] + ")"
    if not s.get("required"):
        return "NOT enforcing: the supervisor process is not installed; only the kill switch and fail-closed gate exist"
    if not s.get("alive"):
        return "supervisor NOT answering: Echo Evolve is closed (fail-closed)"
    return "enforcing: separate process, heartbeat " + str(s["heartbeat_age_s"]) + " s ago" + (", LOCKDOWN active" if s.get("lockdown") else "") + (", approved test window open" if s.get("testing_window") else "")


_orch_cache: dict = {"at": 0.0, "v": None}


def _orchestrator(lock: dict | None = None, supervisor_text: str = "") -> dict:
    """The Orchestrator screen's data (evolve/orchestrator/view.py): modules, engine, tasks, resources, reasoning, feedback, warnings. Reads only; no model call, no task started.
    Cached 10 s like the other heavy sections; the suspension and supervisor warnings (cheap, already known here) are added fresh on every call."""
    if _orch_cache["v"] is None or time.time() - _orch_cache["at"] >= 10:
        try:
            from .orchestrator import view
            v = view.snapshot()
        except Exception as e:  # noqa: BLE001
            v = {"error": type(e).__name__, "modules": [], "warnings": []}
        _orch_cache.update(at=time.time(), v=v)
    out = dict(_orch_cache["v"])
    extra = []
    if lock:
        extra.append({"level": "error", "text": "Echo Evolve is suspended: " + str(lock.get("reason", ""))[:120]})
    if supervisor_text.startswith(("NOT enforcing", "supervisor NOT", "unknown")):
        extra.append({"level": "error" if "NOT answering" in supervisor_text else "warn", "text": "Security supervisor: " + supervisor_text[:120]})
    out["warnings"] = (extra + list(out.get("warnings") or []))[:15]
    return out


_lin_cache: dict = {"at": 0.0, "v": None}


def _model_lineage() -> dict:
    """The Model Lineage screen's data (evolve/models/view.py). Reads only; cached 10 s; a failure becomes an error note, never a broken status."""
    if _lin_cache["v"] is None or time.time() - _lin_cache["at"] >= 10:
        try:
            from .models import view
            v = view.snapshot()
        except Exception as e:  # noqa: BLE001
            v = {"error": type(e).__name__, "models": []}
        _lin_cache.update(at=time.time(), v=v)
    return _lin_cache["v"]


_mem_cache: dict = {"at": 0.0, "v": None}


_extra_cache: dict = {}


def _cached(key: str, fn, seconds: float = 120.0):
    """Phase 7 readers (counts only, read-only), cached so the status call stays fast; a failure is shown as such."""
    hit = _extra_cache.get(key)
    if hit is None or time.time() - hit[0] >= seconds:
        try:
            v = fn()
        except Exception as e:  # noqa: BLE001
            v = {"error": type(e).__name__}
        _extra_cache[key] = (time.time(), v)
        hit = _extra_cache[key]
    return hit[1]


def _unresolved() -> dict:
    from . import unresolved
    return _cached("unresolved", unresolved.collect)


def _turn_checks() -> dict:
    from .orchestrator import turn_checks
    return _cached("turn_checks", turn_checks.report, 600.0)


_truth_cache: dict = {"v": None, "at": 0.0}


def _truth() -> dict:
    """Phase 7: what is actually running (evolve/truth.py). Cached 60 s; a failure is shown as such, never hidden."""
    if _truth_cache["v"] is None or time.time() - _truth_cache["at"] >= 60:
        try:
            from . import truth
            truth.save_daily()
            _truth_cache["v"] = {**truth.snapshot(), "alerts": truth.alerts(), "modules": truth.modules_activity()}
        except Exception as e:  # noqa: BLE001
            _truth_cache["v"] = {"error": type(e).__name__, "components": []}
        _truth_cache["at"] = time.time()
    return _truth_cache["v"]


def _memory_layer() -> dict:
    """The Memory layer screen's data (evolve/memview.py). Reads only; cached 60 s because the procedural report is slow (~3 s); a failure becomes an error note."""
    if _mem_cache["v"] is None or time.time() - _mem_cache["at"] >= 60:
        try:
            from . import memview
            v = memview.snapshot()
        except Exception as e:  # noqa: BLE001
            v = {"error": type(e).__name__}
        _mem_cache.update(at=time.time(), v=v)
    return _mem_cache["v"]


_ops_cache: dict = {"at": 0.0, "v": None}


def _operational() -> dict:
    """The readiness ledger (evolve/operational.py): per module the checks, their evidence and whether it is declared. Cached 60 s (some checks query the database)."""
    if _ops_cache["v"] is None or time.time() - _ops_cache["at"] >= 60:
        try:
            from . import operational
            v = {"modules": operational.summary(), "ids": operational.MODULE_IDS, "attest": [{"module": m, "key": k, "text": operational.ATTEST[m][k], "done": operational.attested(m, k), "blocked": operational.blocked(m, k)} for m, k in operational.attest_keys()]}
        except Exception as e:  # noqa: BLE001
            v = {"error": type(e).__name__}
        _ops_cache.update(at=time.time(), v=v)
    return _ops_cache["v"]


def _waiting() -> dict:
    try:
        from . import decide
        return decide.waiting()
    except Exception as e:  # noqa: BLE001
        return {"candidates": [], "proposals": [], "error": type(e).__name__}


def build(tower: dict | None = None) -> dict:
    cfg = config.load()
    lock = gate.suspended()
    try:
        counts, hist, props = store.counts(), store.history(10), store.proposals("pending", 10)
    except Exception as e:  # noqa: BLE001
        counts, hist, props = {"error": type(e).__name__}, [], []
    mods = modules.inventory()
    state = "suspended" if lock else ("disabled" if not cfg["enabled"] else "idle")
    return {
        "name": "Echo Evolve", "title": "Cognitive Development Engine", "version": VERSION, "generated": round(time.time()),
        "state": state, "enabled": cfg["enabled"], "suspended": lock,
        "summary": f"{sum(m['status'] == 'operational' for m in mods)} of {len(mods)} modules operational; "
                   f"{sum(m['status'] == 'foundation' for m in mods)} foundation only; {sum(m['status'] == 'not_built' for m in mods)} not built.",
        "modules": mods, "views": modules.VIEWS,
        "tower": tower if tower is not None else _tower(), "mac": _resources(),
        "providers": _providers(cfg),
        "security": {"supervisor": _supervisor_text(), "supervisor_status": _supervisor(),
                     "pin": pin.status(), "audit": audit.verify(), "recent_audit": audit.tail(8)},
        "discussions": _discussions(), "waiting": _waiting(), "performance": _performance(), "optimization": _optimization(), "dream": _dream(), "knowledge": _knowledge(), "orchestrator": _orchestrator(lock, _supervisor_text()), "model_lineage": _model_lineage(), "memory_layer": _memory_layer(), "operational": _operational(), "conversation": _conversation(), "counts": counts, "history": hist, "proposals": props,
        "truth": _truth(), "unresolved": _unresolved(), "turn_checks": _turn_checks(),
        "config": {k: cfg[k] for k in ("quiet_hours", "research", "tower")},
    }
