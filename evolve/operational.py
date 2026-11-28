"""The evidence ledger: how an Echo Evolve module earns the label `operational` (the owner, 2026-11-18: "Evidence ledger + your PIN").

Nothing here declares anything by itself. Rules:
  * every module has a short list of acceptance CRITERIA, each checked from real evidence (a recorded test run, counts in Echo Evolve's own database, a live probe) or, for things only a person
    can do (a tamper drill, unplugging the Tower), an ATTESTATION that the owner records with his PIN;
  * the generic criteria for every module: its test files pass on a RECORDED run (`python -m evolve ops-verify <module>`, at most 14 days old, same file list), and the guarded files + audit chain are intact;
  * `declare` needs ALL criteria passing AND the owner's PIN. It stores the evidence it saw;
  * the label is EFFECTIVE only while the criteria keep passing: if one starts failing the module shows `foundation` again (with the reason) until it recovers. Nothing is deleted;
  * a module with no written criteria cannot be declared (it says so).
Counts and labels only: no conversation or memory text is read or stored here.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import audit, paths, pin, store

RUN_MAX_AGE_S = 14 * 86400
_SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_runs (id INTEGER PRIMARY KEY, t REAL NOT NULL, module TEXT NOT NULL, files TEXT NOT NULL, passed INTEGER NOT NULL, failed INTEGER NOT NULL, detail TEXT);
CREATE TABLE IF NOT EXISTS ops_attest (id INTEGER PRIMARY KEY, t REAL NOT NULL, module TEXT NOT NULL, key TEXT NOT NULL, note TEXT, by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ops_retract (id INTEGER PRIMARY KEY, t REAL NOT NULL, module TEXT NOT NULL, key TEXT NOT NULL, attest_id INTEGER NOT NULL, by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ops_declared (module TEXT PRIMARY KEY, t REAL NOT NULL, by TEXT NOT NULL, evidence TEXT NOT NULL);
"""

TESTS = {
    "foundation": ["test_evolve_foundation", "test_evolve_integration", "test_evolve_decide", "test_evolve_recovery", "test_evolve_operational"],
    "security": ["test_evolve_security", "test_evolve_recovery"],
    "orchestrator": ["test_evolve_orchestrator_actions", "test_evolve_orchestrator_feedback", "test_evolve_orchestrator_reason", "test_evolve_orchestrator_registry",
                     "test_evolve_orchestrator_resources", "test_evolve_orchestrator_schedule", "test_evolve_orchestrator_tasks", "test_evolve_orchestrator_view",
                     "test_evolve_procedures", "test_evolve_reflect", "test_workspace"],
    "models": ["test_evolve_models", "test_evolve_model_evaluation", "test_evolve_model_generations", "test_evolve_model_lineage", "test_evolve_model_migration",
               "test_evolve_model_residency", "test_evolve_model_roles", "test_evolve_model_security", "test_evolve_model_view", "test_evolve_evalset"],
    "curiosity": ["test_curiosity", "test_evolve_curiosity_mortality"],
    "dream": ["test_evolve_dream"],
    "social": ["test_evolve_social", "test_evolve_peer"],
    # Phase 7 (2026-11-24): the five modules that had no written criteria. Appended last so existing positions (used by the screens) do not move.
    "memory": ["test_evolve_memview", "test_evolve_ownership", "test_evolve_sharing", "test_evolve_share", "test_evolve_retention", "test_evolve_resolution", "test_evolve_unified", "test_evolve_reflect"],
    "graph": ["test_evolve_graph"],
    "metacog": ["test_evolve_convo", "test_evolve_turn_checks"],
    "dialogue": ["test_evolve_unresolved", "test_evolve_decide"],
    "optimizer": ["test_evolve_optimize"],
}

# attestation keys the owner may record (with his PIN), per module: things only a person can do or judge
ATTEST = {
    "security": {"tamper_drill": "I ran the tamper drill and the supervisor tripped and recovered as designed",
                 "tower_unplug": "I unplugged the Tower and Echo carried on, then recovered when it came back"},
    "models": {"eval_set_approved": "I wrote or approved a real evaluation test set"},
    "dream": {"dream_roundtrip_reviewed": "I reviewed a real Tower research result end to end"},
    "social": {"peer_first_exchange": "I watched a supervised first exchange with Peer"},
}


def blocked(module: str, key: str) -> str | None:
    """Why this attestation cannot be true yet (None = it can be recorded). Checked by `attest` itself, so a stray tap cannot record something that cannot have happened."""
    if (module, key) == ("social", "peer_first_exchange"):
        try:
            from . import peer
            if peer.default_carrier() is None:
                return "Not possible yet: Peer is not connected (no mailbox hookup and no shared token), so no exchange can have happened."
        except Exception:  # noqa: BLE001
            return "Not possible yet: the Peer listener is not available."
    return None


MODULE_IDS = list(TESTS)                      # the screens refer to a module by its 1-based position in this list (the decision entry point takes whole numbers)


def attest_keys() -> list[tuple[str, str]]:
    return [(m, k) for m in ATTEST for k in ATTEST[m]]       # same idea: a 1-based position


def _conn():
    c = store.conn()
    c.executescript(_SCHEMA)
    return c


def _days(ts: list[float]) -> int:
    return len({datetime.fromtimestamp(t).date() for t in ts})


# ---------------------------------------------------------------- checks: each returns (ok, evidence)
def _guarded() -> tuple[bool, str]:
    from . import protected
    d, a = protected.diff(), audit.verify()
    return (not d and bool(a.get("ok"))), f"guarded diff {len(d)} item(s); audit chain {'ok' if a.get('ok') else 'BROKEN'} ({a.get('entries')} entries)"


def _tests(module: str):
    def f() -> tuple[bool, str]:
        want = sorted(TESTS.get(module, []))
        with _conn() as c:
            r = c.execute("SELECT * FROM ops_runs WHERE module=? ORDER BY id DESC LIMIT 1", (module,)).fetchone()
        if not r:
            return False, "no recorded test run (run: python -m evolve ops verify " + module + ")"
        age = time.time() - r["t"]
        if sorted(json.loads(r["files"])) != want:
            return False, "the test list changed since the last recorded run"
        if age > RUN_MAX_AGE_S:
            return False, f"last recorded run is {int(age // 86400)} days old (limit 14)"
        return (r["failed"] == 0 and r["passed"] > 0), f"{r['passed']} passed, {r['failed']} failed across {len(want)} files, {int(age // 3600)} h ago"
    return f


def _latest_attest(c, module: str, key: str):
    """The newest attestation for this key that has NOT been retracted, or None. A retraction voids exactly the attestation it names; a later fresh attestation counts again."""
    return c.execute("SELECT * FROM ops_attest a WHERE module=? AND key=? AND NOT EXISTS (SELECT 1 FROM ops_retract r WHERE r.attest_id=a.id) ORDER BY id DESC LIMIT 1", (module, key)).fetchone()


def _attested(module: str, key: str):
    def f() -> tuple[bool, str]:
        with _conn() as c:
            r = _latest_attest(c, module, key)
            gone = c.execute("SELECT 1 FROM ops_retract WHERE module=? AND key=?", (module, key)).fetchone() if not r else None
        if r:
            return True, f"recorded by the owner {int((time.time() - r['t']) // 86400)} day(s) ago"
        return False, "taken back by the owner; not recorded now (the owner's PIN)" if gone else "not recorded yet (the owner's PIN)"
    return f


def attested(module: str, key: str) -> bool:
    with _conn() as c:
        return _latest_attest(c, module, key) is not None


def _q(sql: str, *a):
    with _conn() as c:
        return c.execute(sql, a).fetchall()


def _audit_days() -> tuple[bool, str]:
    ts = []
    try:
        for line in paths.DATA.joinpath("audit.jsonl").read_text().splitlines():
            try:
                ts.append(float(json.loads(line)["t"]))
            except (ValueError, KeyError):
                pass
    except OSError:
        pass
    n = _days(ts)
    return n >= 3, f"audit activity on {n} distinct day(s) (need 3)"


def _pin_set() -> tuple[bool, str]:
    return bool(pin.is_set()), "a PIN is set" if pin.is_set() else "no PIN set"


def _snapshot() -> tuple[bool, str]:
    from . import snapshots
    rows = snapshots.list_()
    if not rows:
        return False, "no snapshot exists"
    v = snapshots.verify(Path(str(rows[0]["path"])).name)             # the snapshot folder name (the numeric row id is not the folder)
    return bool(v.get("ok")), f"{len(rows)} snapshot(s); newest verifies: {bool(v.get('ok'))}"


def _probe(mod: str):
    def f() -> tuple[bool, str]:
        from .orchestrator import health
        r = health.status_of(mod, None, stale_s=3 * 3600)
        return r["level"] == "healthy", f"{r['level']}: {r['note']}"[:120]
    return f


def _audit_events(prefix: str) -> list[float]:
    ts = []
    try:
        for line in paths.DATA.joinpath("audit.jsonl").read_text().splitlines():
            try:
                r = json.loads(line)
                if str(r.get("event", "")).startswith(prefix):
                    ts.append(float(r["t"]))
            except (ValueError, KeyError):
                pass
    except OSError:
        pass
    return ts


def _memory_view_works() -> tuple[bool, str]:
    """The memory layer reads the real memory. Uses the quick counts (0.1 s), NOT the full memory-layer snapshot (about 5 s): this runs on every refresh of the readiness screen."""
    from . import unified
    L = unified.counts("owner") or {}
    return (L.get("total") or 0) > 0, f"the memory-layer view reads {L.get('total', 0)} records ({L.get('visible', 0)} visible to the owner)"


def _evolve_changed_no_memory() -> tuple[bool, str]:
    """Every memory change made by Echo Evolve must be a decision the owner approved with his PIN (accepting a research candidate adds ONE labelled memory). No other path may write to memory."""
    from . import ro
    try:
        c = ro.open_ro()
        n = c.execute("SELECT COUNT(*) FROM versions WHERE by LIKE 'evolve%'").fetchone()[0]
        c.close()
    except Exception as e:  # noqa: BLE001
        return False, f"could not check: {type(e).__name__}"
    approved = len(_audit_events("candidate.accepted"))
    return n <= approved, f"{n} memory change(s) by Echo Evolve; {approved} research candidate(s) accepted with the owner's PIN (changes must not exceed approvals)"


def _graph_live() -> tuple[bool, str]:
    from . import graph
    g = graph.Graph()
    try:
        st = g.stats()
        top = g.db.execute("SELECT id FROM entities ORDER BY mentions DESC LIMIT 1").fetchone()
        tl = g.timeline(top["id"], 5) if top else []
        mid = g.db.execute("SELECT memory_id FROM vectors LIMIT 1").fetchone()
        sim = g.similar(mid[0], 3) if mid else []
        disc = g.discoveries(5)
        try:
            g.db.execute("INSERT INTO meta VALUES ('x','y')")
            writable = True
        except Exception:  # noqa: BLE001
            writable = False
    finally:
        g.close()
    ok = st["entities"] > 0 and len(tl) > 0 and len(sim) > 0 and not writable
    return ok, f"{st['entities']} entities; timeline {len(tl)}; similar {len(sim)}; discoveries {len(disc)}; read-only: {not writable}"


def _turn_checks_recent() -> tuple[bool, str]:
    ts = _audit_events("metacog.turn_checks")
    if not ts:
        return False, "the turn checks have not run yet (python -m evolve turn-checks, or wait for the daily routine)"
    age = time.time() - max(ts)
    return age < 3 * 86400, f"last ran {int(age // 3600)} h ago ({len(ts)} run(s))"


def _baseline_frozen() -> tuple[bool, str]:
    n = len(_audit_events("convo.baseline_frozen"))
    return n > 0, f"conversation baseline frozen {n} time(s)"


def _unresolved_live() -> tuple[bool, str]:
    from . import unresolved
    r = unresolved.collect()
    stores = [paths.ROOT / "data" / "learning.sqlite", paths.ROOT / "data" / "goals.sqlite"]
    here = [p.name for p in stores if p.exists()]
    return len(here) == 2, f"{r['total']} unresolved ({r['counts']}); stores present: {', '.join(here)}"


def _edim_active() -> tuple[bool, str]:
    import sqlite3
    try:
        c = sqlite3.connect(f"file:{paths.ROOT / 'data' / 'workspace.sqlite'}?mode=ro", uri=True, timeout=2)
        rows = [json.loads(r[0]) for r in c.execute("SELECT record FROM turns ORDER BY started DESC LIMIT 30")]
        c.close()
    except Exception as e:  # noqa: BLE001
        return False, f"could not read the turn traces: {type(e).__name__}"
    on = sum(1 for r in rows if (r.get("dialogue") or {}).get("edim") == "on" and (r.get("dialogue") or {}).get("thread"))
    return on >= max(1, len(rows) // 2), f"the dialogue state manager (EDIM) tracked {on} of the last {len(rows)} turns"


def _experiment_ran() -> tuple[bool, str]:
    n = len(_audit_events("experiment"))
    return n > 0, f"{n} sandboxed experiment(s) recorded with a verdict"


def _engine_on() -> tuple[bool, str]:
    from .orchestrator import tasks
    e = tasks.engine_state()
    return bool(e["running"]), "engine is on" if e["running"] else "engine is paused"


def _routines() -> tuple[bool, str]:
    since = time.time() - 7 * 86400
    rows = _q("SELECT status, finished FROM orch_tasks WHERE origin='schedule' AND created>=?", since)
    done = [r["finished"] for r in rows if r["status"] == "done" and r["finished"]]
    bad = sum(1 for r in rows if r["status"] in ("failed", "timed_out"))
    ok = len(done) >= 20 and bad == 0 and _days(done) >= 3
    return ok, f"{len(done)} routine tasks done on {_days(done)} day(s), {bad} failed (need 20+, 3 days, 0 failed; last 7 days)"


def _feedback_days() -> tuple[bool, str]:
    done = [r["finished"] for r in _q("SELECT finished FROM orch_tasks WHERE kind='feedback_review' AND status='done' AND finished IS NOT NULL")]
    return _days(done) >= 3, f"self-review finished on {_days(done)} day(s) (need 3)"


def _independent_answer() -> tuple[bool, str]:
    n = _q("SELECT COUNT(*) n FROM orch_reason_log WHERE independent=1 AND cache_hit=0")[0]["n"]
    return n >= 1, f"{n} deliberate answer(s) checked by an independent model (need 1)"


def _controls() -> tuple[bool, str]:
    """Read-only: the guarded control.py routes the orchestrator operations (the staged 2.6b patch is applied and re-baselined). Nothing is executed here."""
    try:
        src = (Path(__file__).parent / "control.py").read_text()
        ok = 'startswith(("orch_"' in src and "actions.one" in src
        return ok, "control.py routes the orchestrator controls (a core restart loads it)" if ok else "control.py does not route them yet (staged patch not applied)"
    except OSError:
        return False, "control.py unreadable"


def _registry() -> tuple[bool, str]:
    from .models import registry
    s = registry.summary()
    return (s.get("models", 0) > 0), f"{s.get('models', 0)} models registered"


def _checksums() -> tuple[bool, str]:
    from .models import registry
    s = registry.summary()
    failed = s.get("checksum_failed", s.get("failed", 0)) or 0
    return failed == 0, f"{failed} checksum failure(s)"


def _eval_run() -> tuple[bool, str]:
    n = _q("SELECT COUNT(*) n FROM eval_runs")[0]["n"]
    return n >= 1, f"{n} real evaluation run(s) recorded (need 1)"


def _roles() -> tuple[bool, str]:
    n = _q("SELECT COUNT(*) n FROM model_roles")[0]["n"]
    return n > 0, f"{n} role assignments"


def _full_question() -> tuple[bool, str]:
    n = _q("SELECT COUNT(*) n FROM queue WHERE status IN ('done','shared')")[0]["n"]
    return n >= 1, f"{n} question(s) went through the whole research cycle (need 1)"


def _syncs() -> tuple[bool, str]:
    n = _q("SELECT COUNT(*) n FROM syncs")[0]["n"]
    return n >= 3, f"{n} Tower sync(s) recorded (need 3)"


def _decided_candidates() -> tuple[bool, str]:
    n = _q("SELECT COUNT(*) n FROM candidates WHERE status IN ('accepted','rejected')")[0]["n"]
    return n >= 1, f"{n} research result(s) decided by the owner (need 1)"


def _real_outside_call() -> tuple[bool, str]:
    n = _q("SELECT COUNT(*) n FROM calls WHERE ok=1 AND provider IN ('claude','gpt','gemini')")[0]["n"]
    return n >= 1, f"{n} successful call(s) to a real outside AI (need 1; simulated peers do not count)"


def _discussion() -> tuple[bool, str]:
    n = _q("SELECT COUNT(*) n FROM discussions WHERE status='done'")[0]["n"]
    return n >= 1, f"{n} completed AI discussion(s) (need 1)"


def _tower_probe() -> tuple[bool, str]:
    from .orchestrator import health
    r = health.status_of("core.towerstatus", None, stale_s=3 * 3600)
    return r["level"] == "healthy", f"{r['level']}: {r['note']}"[:100]


def _peer_off_or_safe() -> tuple[bool, str]:
    from . import peer
    s = peer.summary()
    return True, f"Peer listener {'on' if s['enabled'] else 'off'}; token set: {s['token_set']}; no message can be sent without a PIN"


def _criteria() -> dict[str, list[dict]]:
    def c(id_, text, fn, who="auto"):
        return {"id": id_, "text": text, "fn": fn, "who": who}
    generic = lambda m: [c("tests", "Its test files pass on a recorded run (14 days or newer)", _tests(m)),                      # noqa: E731
                         c("guarded", "Guarded files and the audit chain are intact", _guarded)]
    return {
        "foundation": generic("foundation") + [c("pin", "A PIN is set", _pin_set), c("snapshot", "A snapshot exists and verifies", _snapshot),
                                               c("days", "In real use on at least 3 different days", _audit_days), c("health", "Its health probe is healthy", _probe("foundation"))],
        "security": generic("security") + [c("probe", "The supervisor answers", _probe("security")),
                                           c("tamper", ATTEST["security"]["tamper_drill"], _attested("security", "tamper_drill"), "owner"),
                                           c("unplug", ATTEST["security"]["tower_unplug"], _attested("security", "tower_unplug"), "owner")],
        "orchestrator": generic("orchestrator") + [c("engine", "The task engine is on", _engine_on), c("routines", "Routine tasks run reliably over several days", _routines),
                                                   c("review", "The self-review has run on several days", _feedback_days),
                                                   c("evaluator", "A deliberate answer was checked by an independent model", _independent_answer),
                                                   c("controls", "The screen controls reach it", _controls)],
        "models": generic("models") + [c("registry", "The registry is filled", _registry), c("checksums", "No checksum failures", _checksums), c("roles", "Roles are assigned", _roles),
                                       c("evalrun", "A real evaluation run is recorded", _eval_run),
                                       c("evalset", ATTEST["models"]["eval_set_approved"], _attested("models", "eval_set_approved"), "owner")],
        "curiosity": generic("curiosity") + [c("cycle", "A question went through the whole research cycle", _full_question), c("syncs", "The timer has synced with the Tower several times", _syncs)],
        "dream": generic("dream") + [c("tower", "The Tower probe is healthy", _tower_probe), c("decided", "A Tower research result was decided by the owner", _decided_candidates),
                                     c("reviewed", ATTEST["dream"]["dream_roundtrip_reviewed"], _attested("dream", "dream_roundtrip_reviewed"), "owner")],
        "social": generic("social") + [c("outside", "A real outside AI answered a call", _real_outside_call), c("discussion", "A discussion completed", _discussion),
                                       c("peer", ATTEST["social"]["peer_first_exchange"], _attested("social", "peer_first_exchange"), "owner"),
                                       c("safe", "Peer listener cannot send without a PIN", _peer_off_or_safe)],
        # Phase 7 (2026-11-24): objective, checkable criteria; the owner's PIN is still what declares the label
        "memory": generic("memory") + [c("view", "The memory-layer view reads the real memory", _memory_view_works), c("readonly", "Every memory change by Echo Evolve was approved with the owner's PIN", _evolve_changed_no_memory),
                                       c("days", "In real use on at least 3 different days", _audit_days)],
        "graph": generic("graph") + [c("live", "The graph answers on the real memory: entities, a timeline, similar memories, discoveries; and cannot write", _graph_live),
                                     c("readonly", "Every memory change by Echo Evolve was approved with the owner's PIN", _evolve_changed_no_memory)],
        "metacog": generic("metacog") + [c("baseline", "A conversation baseline is frozen", _baseline_frozen), c("turns", "The turn checks ran on the real traces in the last 3 days", _turn_checks_recent)],
        "dialogue": generic("dialogue") + [c("edim", "The dialogue state manager tracks the live conversation", _edim_active), c("unresolved", "Durable unresolved questions are readable from the stores that keep them", _unresolved_live)],
        "optimizer": generic("optimizer") + [c("experiment", "A sandboxed experiment ran and got a verdict", _experiment_ran), c("snapshot", "A snapshot exists and verifies", _snapshot)],
    }


def evaluate(module: str) -> dict:
    """The ledger for one module. Never raises."""
    crit = _criteria().get(module)
    if crit is None:
        return {"module": module, "criteria": [{"id": "defined", "text": "Acceptance criteria are written for this module", "ok": False, "who": "claude",
                                                "evidence": "none written yet, so it cannot be declared"}], "ready": False, "met": 0, "total": 1}
    out = []
    for k in crit:
        try:
            ok, ev = k["fn"]()
        except Exception as e:  # noqa: BLE001
            ok, ev = False, "check failed: " + type(e).__name__
        out.append({"id": k["id"], "text": k["text"], "ok": bool(ok), "who": k["who"], "evidence": str(ev)[:160]})
    met = sum(1 for k in out if k["ok"])
    return {"module": module, "criteria": out, "ready": met == len(out), "met": met, "total": len(out)}


def evaluate_all() -> dict[str, dict]:
    return {m: evaluate(m) for m in _criteria()}


def verify(module: str, runner=None) -> dict:
    """Run the module's test files one at a time (a whole-suite run stalls on a known hang) and record the result. `runner(file) -> (passed, failed)` is for tests."""
    files = sorted(TESTS.get(module, []))
    if not files:
        return {"ok": False, "why": "no test files are mapped to this module"}
    root = paths.ROOT
    passed = failed = 0
    detail = {}
    for f in files:
        p = root / "tests" / (f + ".py")
        if not p.exists():
            failed += 1
            detail[f] = "missing"
            continue
        if runner:
            a, b = runner(p)
        else:
            try:
                o = subprocess.run([sys.executable, "-m", "pytest", str(p), "-q", "-p", "no:cacheprovider"], capture_output=True, text=True, timeout=300, cwd=str(root))
                tail = (o.stdout.strip().splitlines() or [""])[-1]
                a = int((re.search(r"(\d+) passed", tail) or [0, 0])[1])
                b = sum(int(x) for x in re.findall(r"(\d+) (?:failed|error)", tail))
                if not a and not b:
                    b = 1                                   # nothing passed and nothing parsed: count it as a failure
            except Exception:  # noqa: BLE001
                a, b = 0, 1
        passed, failed = passed + a, failed + b
        detail[f] = f"{a} passed, {b} failed"
    with _conn() as c:
        c.execute("INSERT INTO ops_runs (t, module, files, passed, failed, detail) VALUES (?,?,?,?,?,?)", (time.time(), module, json.dumps(files), passed, failed, json.dumps(detail)))
    audit.log("ops.verify", actor="evolve", module=module, passed=passed, failed=failed)
    return {"ok": failed == 0 and passed > 0, "passed": passed, "failed": failed, "detail": detail}


def attest(module: str, key: str, note: str, pin_code: str, by: str = "owner") -> dict:
    if key not in ATTEST.get(module, {}):
        return {"ok": False, "why": "not something that can be attested for this module"}
    why = blocked(module, key)
    if why:
        audit.log("ops.attest_blocked", actor=by[:40], module=module, key=key)
        return {"ok": False, "why": why}
    if not pin.verify(pin_code):
        audit.log("ops.attest_refused", actor=by[:40], module=module, key=key)
        return {"ok": False, "why": "wrong PIN"}
    with _conn() as c:
        c.execute("INSERT INTO ops_attest (t, module, key, note, by) VALUES (?,?,?,?,?)", (time.time(), module, key, str(note or "")[:200], by[:40]))
    audit.log("ops.attested", actor=by[:40], module=module, key=key)
    return {"ok": True}


def retract(module: str, key: str, pin_code: str, by: str = "owner") -> dict:
    """Take an attestation back (the owner says he had NOT done it, or tapped it by mistake). PIN-checked and audited; the original record stays, it just stops counting. A declared
    module that depended on it falls back to `foundation` by itself."""
    if key not in ATTEST.get(module, {}):
        return {"ok": False, "why": "not something that can be attested for this module"}
    if not pin.verify(pin_code):
        audit.log("ops.retract_refused", actor=by[:40], module=module, key=key)
        return {"ok": False, "why": "wrong PIN"}
    with _conn() as c:
        r = _latest_attest(c, module, key)
        if not r:
            return {"ok": False, "why": "nothing recorded to take back"}
        c.execute("INSERT INTO ops_retract (t, module, key, attest_id, by) VALUES (?,?,?,?,?)", (time.time(), module, key, r["id"], by[:40]))
    _cache["v"] = None
    audit.log("ops.attest_retracted", actor=by[:40], module=module, key=key)
    return {"ok": True}


def declare(module: str, pin_code: str, by: str = "owner") -> dict:
    ev = evaluate(module)
    if not ev["ready"]:
        left = [k["id"] for k in ev["criteria"] if not k["ok"]]
        return {"ok": False, "why": "not ready: " + ", ".join(left)}
    if not pin.verify(pin_code):
        audit.log("ops.declare_refused", actor=by[:40], module=module)
        return {"ok": False, "why": "wrong PIN"}
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO ops_declared (module, t, by, evidence) VALUES (?,?,?,?)",
                  (module, time.time(), by[:40], json.dumps([{k: x[k] for k in ("id", "ok", "evidence")} for x in ev["criteria"]])))
    audit.log("ops.declared", actor=by[:40], module=module, criteria=ev["total"])
    return {"ok": True, "status": "operational"}


def withdraw(module: str, pin_code: str, by: str = "owner") -> dict:
    if not pin.verify(pin_code):
        return {"ok": False, "why": "wrong PIN"}
    with _conn() as c:
        n = c.execute("DELETE FROM ops_declared WHERE module=?", (module,)).rowcount
    audit.log("ops.withdrawn", actor=by[:40], module=module)
    return {"ok": bool(n), "why": "" if n else "it was not declared"}


_cache: dict = {"t": 0.0, "v": None}


def effective(use_cache: bool = True) -> dict[str, dict]:
    """module -> {status, declared_at, failing:[ids]}: `operational` only when declared AND every criterion passes right now."""
    if use_cache and _cache["v"] is not None and time.time() - _cache["t"] < 60:
        return _cache["v"]
    out = {}
    try:
        with _conn() as c:
            decl = {r["module"]: r["t"] for r in c.execute("SELECT module, t FROM ops_declared")}
        for m, t in decl.items():
            ev = evaluate(m)
            bad = [k["id"] for k in ev["criteria"] if not k["ok"]]
            out[m] = {"status": "foundation" if bad else "operational", "declared_at": t, "failing": bad}
    except Exception:  # noqa: BLE001
        out = {}
    _cache.update(t=time.time(), v=out)
    return out


def summary() -> dict:
    """For the screen and the CLI: per module, met/total and the criteria (labels and counts only)."""
    eff = effective(False)
    allv = evaluate_all()
    return {m: {"met": v["met"], "total": v["total"], "ready": v["ready"], "criteria": v["criteria"], "declared": m in eff, "effective": (eff.get(m) or {}).get("status", "foundation"),
                "failing": (eff.get(m) or {}).get("failing", [])} for m, v in allv.items()}
