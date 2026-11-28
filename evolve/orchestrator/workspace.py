"""Shared cognitive workspace for Echo Evolve's tasks (step 2.3): the one place a task keeps its context, retrieved-memory references, intermediate
results and evidence, each with a claim class and a confidence. It is NOT Echo's conversation workspace (core/workspace.py, per-turn, text-free) and not a memory.

Rules (tested):
  * Entries carry ids and short labels, never conversation text; content is clipped to 1500 characters.
  * The workspace can only assign `inferred` or `speculative`. `verified` and `user_provided` are earned elsewhere (evolve/graph.py verifications, the owner) and are refused here.
  * Anything from a dream or hypothesis source is forced to `speculative`, and a speculative entry's confidence is capped at 0.5: an uncertain conclusion never becomes a fact here.
  * Memory references are checked against evolve/ownership.py (Directive Stage 3, step 3.10): the owner is DERIVED from the memory itself, never taken from the caller (a caller that
    declares a different owner is refused). A task about the owner may use only what the owner may see, a task about the loved one only what the loved one may see, and a task about nobody in particular
    (Echo Evolve's own work) only what is meant for both. Unknown owner = nobody. The classifier is looked up through `classify_memory_id` (replaceable in tests).
  * An entry can be flagged as contradicting another; the summary counts unresolved contradictions (used by System 2 in step 2.4)."""
from __future__ import annotations

import time

from .. import store

KINDS = ("context", "memory_ref", "intermediate", "evidence", "note")
ASSIGNABLE = ("inferred", "speculative")
FORCED_SPECULATIVE = ("dream", "hypothesis", "dreams", "hypotheses")
SPECULATIVE_CAP = 0.5
CLIP = 1500
RANK = {"verified": 0, "user_provided": 1, "inferred": 2, "speculative": 3}

def classify_memory_id(ref) -> dict:
    from .. import ownership
    return ownership.classify_id(ref)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS orch_workspace (id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL, t REAL NOT NULL, kind TEXT NOT NULL, module TEXT, content TEXT, ref TEXT,
  owner TEXT, source TEXT, claim_class TEXT, confidence REAL, contradicts INTEGER, resolved INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS orch_ws_task ON orch_workspace(task_id);
"""


def _conn():
    c = store.conn()
    c.executescript(_SCHEMA)
    return c


def add(task_id: int, kind: str, content: str = "", *, module: str = "orchestrator", source: str = "", claim_class: str | None = None, confidence: float | None = None,
        ref: str | None = None, owner: str | None = None, contradicts: int | None = None) -> dict:
    if kind not in KINDS:
        return {"ok": False, "why": f"unknown kind {kind!r}"}
    with _conn() as c:
        t = c.execute("SELECT id, person FROM orch_tasks WHERE id=?", (task_id,)).fetchone() if _has_tasks(c) else None
    if t is None:
        return {"ok": False, "why": "unknown task"}
    if kind == "memory_ref":
        if not ref:
            return {"ok": False, "why": "a memory reference needs an id"}
        from .. import ownership, sharing
        cls = classify_memory_id(ref)
        if owner is not None and owner != cls["owner"]:
            return {"ok": False, "why": f"declared owner {owner!r} does not match the derived owner {cls['owner']!r}: the owner is never taken from the caller"}
        viewer = t["person"] if t["person"] in ("owner", "loved_one") else None
        ok, why = ownership.visible(cls, viewer, sharing.active_rules())        # approved sharing rules only; fails closed
        if not ok:
            return {"ok": False, "why": why}
        owner = cls["owner"]
    cls = claim_class
    if cls is not None and cls not in ASSIGNABLE:
        return {"ok": False, "why": f"the workspace can't assign {cls!r}; only {', '.join(ASSIGNABLE)} (verified/user_provided are earned elsewhere)"}
    if kind in ("evidence", "intermediate"):
        cls = cls or "inferred"
        if any(w in (source or "").lower() or w in (module or "").lower() for w in FORCED_SPECULATIVE):
            cls = "speculative"
    conf = None if confidence is None else max(0.0, min(1.0, float(confidence)))
    if cls == "speculative" and conf is not None:
        conf = min(conf, SPECULATIVE_CAP)
    with _conn() as c:
        i = c.execute("INSERT INTO orch_workspace (task_id, t, kind, module, content, ref, owner, source, claim_class, confidence, contradicts) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (task_id, time.time(), kind, module[:40], (content or "")[:CLIP], ref, owner, (source or "")[:80], cls, conf, contradicts)).lastrowid
    return {"ok": True, "id": i, "claim_class": cls, "confidence": conf}


def _has_tasks(c) -> bool:
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orch_tasks'").fetchone() is not None


def resolve(entry_id: int) -> bool:
    with _conn() as c:
        return c.execute("UPDATE orch_workspace SET resolved=1 WHERE id=?", (entry_id,)).rowcount > 0


def entries(task_id: int, kind: str | None = None) -> list[dict]:
    q, a = "SELECT * FROM orch_workspace WHERE task_id=?", [task_id]
    if kind:
        q += " AND kind=?"
        a.append(kind)
    with _conn() as c:
        return [dict(r) for r in c.execute(q + " ORDER BY id", a)]


def summary(task_id: int) -> dict:
    es = entries(task_id)
    by_kind: dict[str, int] = {}
    for e in es:
        by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
    claims = [e for e in es if e["claim_class"]]
    confs = [e["confidence"] for e in claims if e["confidence"] is not None]
    weakest = max((e["claim_class"] for e in claims), key=lambda c: RANK[c], default=None)
    open_contra = [e["id"] for e in es if e["contradicts"] and not e["resolved"]]
    return {"task_id": task_id, "entries": len(es), "by_kind": by_kind, "weakest_class": weakest, "min_confidence": min(confs) if confs else None,
            "mean_confidence": round(sum(confs) / len(confs), 3) if confs else None, "unresolved_contradictions": open_contra}


def attach_core_context(task_id: int, snap: dict | None = None) -> dict:
    """Store the ids Echo's working memory is holding right now (memory ids and counts only). `snap` is injectable for tests."""
    try:
        if snap is None:
            from .. import working
            snap = working.snapshot()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "why": f"working memory not readable ({type(e).__name__})"}
    ids = [str(i) for i in (snap.get("focus") or {}).get("memory_ids", [])][:12]
    conv = snap.get("conversation") or {}
    note = f"focus memory ids: {', '.join(ids) or 'none'}; open questions: {(snap.get('unresolved_questions') or {}).get('open', 0)}; active thread: {'yes' if conv.get('active_thread') else 'no'}"
    return add(task_id, "context", note, module="core.workspace", source="working snapshot")


def clear(task_id: int) -> int:
    with _conn() as c:
        return c.execute("DELETE FROM orch_workspace WHERE task_id=?", (task_id,)).rowcount
