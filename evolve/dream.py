"""Dream Machine / Tower courier (Stage 5). The Mac is the permanent coordinator; the Tower is optional. All traffic goes through the EXISTING Dream Bridge control API
(127.0.0.1:47803/newtricks, encrypted + paired to the Tower), the same path core/towerstatus.py uses. Contract: docs/evolve/TOWER_CONTRACT_evolve_research.md.
tick() does one pass and returns a report; it never loops and never raises, so scheduling it later is a separate, deliberate step.
When the Tower is away nothing is lost: the queue is a database. When it is back: bridge answers health -> service identity matches what the owner trusted ->
every job already submitted is re-asked BY ITS ID before anything new is sent -> results are checked -> only then is new work dispatched."""
from __future__ import annotations

import json
import time
import uuid

import httpx

from . import audit, curiosity, gate, paths, store
from .social import guard

URL = "http://127.0.0.1:47803/newtricks"
CAP = "evolve.research"
MAX_RESULT = 16_000
MAX_ITEMS = 8
KINDS = ("imagination", "hypothesis")                  # the Tower can never produce 'verified'
IDENT = lambda: paths.PROTECTED / "tower_identity.json"      # noqa: E731


def _post(payload: dict, timeout: float) -> dict:
    r = httpx.post(URL, json=payload, timeout=timeout)
    v = r.json()
    if not isinstance(v, dict):
        raise ValueError("not an object")
    return v


def trusted_identity() -> dict | None:
    try:
        d = json.loads(IDENT().read_text())
        return d if isinstance(d, dict) and d.get("gpu_name") else None
    except (OSError, ValueError):
        return None


def trust_current(post=None) -> dict:
    """the owner's step: record the Tower that is answering right now as the expected service. Refuses if it isn't answering."""
    try:
        h = (post or _post)({"op": "health"}, 5)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "why": f"bridge not answering ({type(e).__name__})"}
    gpu = (h.get("gpu") or {}).get("name") if isinstance(h.get("gpu"), dict) else None
    if h.get("status") != "ok" or not gpu:
        return {"ok": False, "why": "the Tower isn't online"}
    paths.ensure()
    IDENT().write_text(json.dumps({"gpu_name": str(gpu)[:80], "trusted_at": round(time.time())}))
    audit.log("tower.identity_trusted", actor="owner", gpu=str(gpu)[:60])
    try:
        from . import protected
        if protected.load() is not None:
            protected.record("tower identity trusted", actor="owner")
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "gpu_name": gpu}


def clean_result(res, job_id: str, tower: str) -> tuple[dict | None, dict]:
    """Validate what the Tower sent. Returns (clean result or None, notes). Hostile or malformed content is dropped, never repaired."""
    notes = {"dropped_kind": 0, "quarantined": 0, "dropped_over_cap": 0}
    if not isinstance(res, dict) or len(json.dumps(res)) > MAX_RESULT or not isinstance(res.get("items"), list):
        return None, notes | {"error": "malformed or oversize result"}
    items = []
    for it in res["items"]:
        if not isinstance(it, dict):
            continue
        if len(items) >= MAX_ITEMS:
            notes["dropped_over_cap"] += 1
            continue
        if it.get("kind") not in KINDS:
            notes["dropped_kind"] += 1
            continue
        q = guard.inbound(str(it.get("text", "")), "tower")
        if q.quarantined or not q.text.strip():
            notes["quarantined"] += 1
            continue
        try:
            conf = max(0.0, min(1.0, float(it.get("confidence", 0))))
        except (TypeError, ValueError):
            conf = 0.0
        items.append({"kind": it["kind"], "text": q.text[:400], "confidence": conf, "rationale": guard.inbound(str(it.get("rationale", "")), "tower").text[:300],
                      "suggests_check": guard.inbound(str(it.get("suggests_check", "")), "tower").text[:200], "flags": q.flags})
    return {"model": str(res.get("model", ""))[:60], "task": str(res.get("task", ""))[:30], "items": items, "job_id": job_id, "tower": tower,
            "received": round(time.time()), "label": "UNVERIFIED: imagination and hypotheses, produced by the Tower's model"}, notes


def _finish(item: dict, res, tower: str) -> str:
    clean, notes = clean_result(res, item["job_id"], tower)
    with store.conn() as c:
        if clean is None:
            c.execute("UPDATE queue SET status='failed', reason=?, updated=? WHERE id=?", (notes["error"], time.time(), item["id"]))
            audit.log("dream.bad_result", item=item["id"], **notes)
            return "failed"
        c.execute("UPDATE queue SET status='done', result=?, reason=?, updated=? WHERE id=?", (json.dumps(clean), json.dumps(notes), time.time(), item["id"]))
        n = 0
        for it in clean["items"]:
            if it["kind"] == "hypothesis" and it["confidence"] >= 0.4:         # imagination stays in the result; only testable hypotheses become candidates
                c.execute("INSERT INTO candidates (created, text, trust, provenance, discussion_id) VALUES (?,?,?,?,NULL)",
                          (time.time(), it["text"], "speculative", json.dumps({"tower": tower, "job": item["job_id"], "kind": "hypothesis", "unverified": True, "check": it["suggests_check"]})))
                n += 1
    store.add_history("dream", f"Tower research done: {item['question'][:100]} ({len(clean['items'])} items, {n} candidates)", source="tower", detail={"item": item["id"]})
    audit.log("dream.done", item=item["id"], job=item["job_id"], items=len(clean["items"]), **notes)
    return "done"


PERMANENT = {"task_not_supported", "input_too_large", "no_such_task"}          # retrying can't help


def _reason(r: dict) -> str:
    """Tower replies carry `reason_code` even on status ok (contract v1.1): read it from wherever it is."""
    return str(r.get("reason_code") or r.get("state") or r.get("status") or "")[:60]


def _fail_back(item: dict, why: str, code: str = "") -> None:
    """Back in line (3 strikes), under a NEW job id: the Tower keeps a failed job under its id and would answer a resubmit with the same failure."""
    perm = code in PERMANENT
    with store.conn() as c:
        c.execute("UPDATE queue SET status=CASE WHEN ? OR attempts+1>=3 THEN 'failed' ELSE 'queued' END, attempts=attempts+1, job_id=NULL, reason=?, updated=? WHERE id=?",
                  (1 if perm else 0, why[:120], time.time(), item["id"]))


def tick(post=None, now: float | None = None) -> dict:
    """One synchronisation pass. report = {tower, identity, reconciled, dispatched, skipped, ...}. Safe to call any time."""
    post = post or _post
    rep: dict = {"tower": "unknown", "reconciled": [], "dispatched": None}
    if not gate.allowed():
        return rep | {"tower": "skipped", "why": "Echo Evolve is off or suspended"}
    try:
        h = post({"op": "health"}, 5)
    except Exception as e:  # noqa: BLE001
        return rep | {"tower": "offline", "why": f"bridge not answering ({type(e).__name__}); queue kept, {curiosity.summary()['counts']}"}
    if h.get("status") != "ok":
        return rep | {"tower": "offline", "why": str(h.get("reason") or h.get("status") or "offline")[:120]}
    gpu = (h.get("gpu") or {}).get("name") if isinstance(h.get("gpu"), dict) else None
    exp = trusted_identity()
    if not exp:
        return rep | {"tower": "online", "identity": "not trusted yet", "why": "the owner must run `python -m evolve tower-trust` once; nothing is sent until then"}
    if gpu != exp["gpu_name"]:
        audit.log("dream.identity_mismatch", expected=exp["gpu_name"][:40], got=str(gpu)[:40])
        return rep | {"tower": "online", "identity": "MISMATCH", "why": "the service answering is not the Tower the owner trusted; nothing sent"}
    rep |= {"tower": "online", "identity": "ok"}
    tower = exp["gpu_name"]
    with store.conn() as c:
        sub = [dict(r) for r in c.execute("SELECT * FROM queue WHERE status='submitted'")]
    for it in sub:                                                          # reconcile BEFORE sending anything new
        try:
            s = post({"op": "status", "job_id": it["job_id"]}, 5)
            st = s.get("state")
            if st == "done":
                r = post({"op": "result", "job_id": it["job_id"]}, 8)
                rep["reconciled"].append({"item": it["id"], "result": _finish(it, r.get("result"), tower)})
            elif st in ("queued", "running"):
                rep["reconciled"].append({"item": it["id"], "result": st})
            else:                                                           # failed, cancelled, unknown job (e.g. the Tower restarted): back in line with a new id
                _fail_back(it, f"tower said {_reason(s)}", _reason(s))
                rep["reconciled"].append({"item": it["id"], "result": "requeued"})
        except Exception as e:  # noqa: BLE001
            rep["reconciled"].append({"item": it["id"], "result": f"unreachable ({type(e).__name__})"})
    with store.conn() as c:
        busy = c.execute("SELECT COUNT(*) FROM queue WHERE status='submitted'").fetchone()[0]
    if busy:
        return rep | {"skipped": "a job is still running there (one at a time)"}
    if curiosity.budget_left() <= 0:
        return rep | {"skipped": "today's research budget is used"}
    item = curiosity.next_item()
    if not item:
        return rep | {"skipped": "nothing queued"}
    try:
        caps = post({"op": "discover"}, 5).get("capabilities") or []
    except Exception:  # noqa: BLE001
        caps = []
    if not any(isinstance(c, dict) and c.get("id") == CAP for c in caps):
        return rep | {"skipped": f"the Tower doesn't offer {CAP} yet"}
    job = item.get("job_id") or str(uuid.uuid4())
    sendable, why = guard.outbound(item["question"], max_len=600)
    if not sendable:
        with store.conn() as c:
            c.execute("UPDATE queue SET status='dismissed', reason=? WHERE id=?", ("blocked by outbound guard: " + "; ".join(why), item["id"]))
        return rep | {"skipped": "question blocked by the outbound guard"}
    with store.conn() as c:
        c.execute("UPDATE queue SET job_id=?, submitted=?, status='submitted', updated=? WHERE id=?", (job, time.time(), time.time(), item["id"]))
    item["job_id"] = job
    try:
        r = post({"op": "submit", "job_id": job, "capability": CAP,
                  "input": {"task": item["task"], "question": item["question"], "context": [], "limits": {"max_hypotheses": 4, "max_tokens": 700}}}, 8)
    except Exception as e:  # noqa: BLE001
        return rep | {"dispatched": item["id"], "note": f"sent but no answer yet ({type(e).__name__}); will be re-asked by id"}
    if r.get("status") == "ok" and r.get("state") == "done":
        rep["dispatched"] = {"item": item["id"], "result": _finish(item, r.get("result"), tower)}
    elif r.get("status") == "ok" and r.get("state") in ("queued", "running"):
        rep["dispatched"] = {"item": item["id"], "result": r["state"]}
    elif r.get("status") == "unavailable" and r.get("reason_code") == "input_too_large" or (r.get("status") == "ok" and r.get("state") == "failed"):
        _fail_back(item, f"tower said {_reason(r)}", _reason(r))
        rep["dispatched"] = {"item": item["id"], "result": "failed: " + _reason(r)}
    elif r.get("status") in ("unavailable", "busy") or r.get("reason_code") in ("busy", "offline"):      # busy is not the job's fault: back in line, no strike
        with store.conn() as c:
            c.execute("UPDATE queue SET status='queued', reason=?, updated=? WHERE id=?", (str(r.get("reason_code") or r.get("status"))[:60], time.time(), item["id"]))
        rep["dispatched"] = {"item": item["id"], "result": "tower busy, kept in line"}
    else:
        _fail_back(item, f"tower said {r.get('status')}/{_reason(r)}", _reason(r))
        rep["dispatched"] = {"item": item["id"], "result": "requeued"}
    audit.log("dream.dispatch", item=item["id"], job=job, outcome=str(rep["dispatched"]["result"]))
    return rep


def sync(post=None) -> dict:
    """tick() plus a note of when it ran and what happened (shown on the dashboard)."""
    rep = tick(post)
    try:
        with store.conn() as c:
            q = c.execute("SELECT COUNT(*), MIN(created) FROM queue WHERE status='queued'").fetchone()
            c.execute("INSERT INTO syncs (t, tower, queued, oldest_wait_s) VALUES (?,?,?,?)", (time.time(), rep.get("tower"), q[0], (time.time() - q[1]) if q[1] else 0))
            c.execute("INSERT OR REPLACE INTO meta VALUES ('last_sync', ?)", (json.dumps({"at": round(time.time()), "tower": rep.get("tower"), "why": rep.get("why") or rep.get("skipped") or ""}),))
    except Exception:  # noqa: BLE001
        pass
    return rep


def last_sync() -> dict | None:
    try:
        with store.conn() as c:
            r = c.execute("SELECT value FROM meta WHERE key='last_sync'").fetchone()
        return json.loads(r[0]) if r else None
    except Exception:  # noqa: BLE001
        return None
