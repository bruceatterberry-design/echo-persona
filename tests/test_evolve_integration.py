"""Stage 7 pieces: connecting new information to memory, the Tower as a collaborator, accepting a candidate into memory (PIN only, always 'inferred')."""
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_evolve_graph import DDL  # noqa: E402


@pytest.fixture()
def ev(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    (tmp_path / "data").mkdir()
    db = sqlite3.connect(tmp_path / "data" / "memory.sqlite")
    db.executescript(DDL + "CREATE VIRTUAL TABLE memories_fts USING fts5(content, content='memories', content_rowid='id');")
    now = time.time()
    for i, c, st, tb in ((1, "We hang out by the lake in Dunlap every summer", "confirmed", "owner"), (2, "Milo naps on the porch", "inferred", None), (3, "Her IEP goals for the classroom", "confirmed", "loved_one"), (4, "The lake froze solid in January", "inferred", None)):
        db.execute("INSERT INTO memories VALUES (?,?,?,?,1,'x',?,?,?,NULL)", (i, "fact", c, st, now, now, tb))
        db.execute("INSERT INTO memories_fts(rowid, content) VALUES (?,?)", (i, c))
    db.execute("UPDATE memories SET hidden=? WHERE id=4", (now,))
    db.execute("INSERT INTO entities VALUES (1,'pet','Milo',NULL,1,?,?,?,'seed')", (now, now, now)); db.execute("INSERT INTO entities VALUES (2,'place','Dunlap',NULL,1,?,?,?,'seed')", (now, now, now))
    db.commit(); db.close()
    from evolve import audit, connect, dream, gate, paths, pin, routes, store
    from evolve.social import adapters
    return type("E", (), dict(audit=audit, connect=connect, dream=dream, gate=gate, paths=paths, pin=pin, routes=routes, store=store, adapters=adapters, root=tmp_path))


def test_new_information_is_connected_to_existing_memory(ev):
    r = ev.connect.related("Researchers found that the lake near Dunlap freezes earlier when cold air arrives; Milo would not care")
    assert {e["name"] for e in r["entities"]} == {"Dunlap", "Milo"}
    ids = [m["memory_id"] for m in r["memories"]]
    assert 1 in ids and 3 not in ids and 4 not in ids                         # the related memory is found; private and forgotten ones never
    assert next(m for m in r["memories"] if m["memory_id"] == 1)["claim"] == "user_provided"
    assert "none is verified" in r["label"]
    with ev.store.conn() as c:
        c.execute("INSERT INTO discussions (created, question, mode, by, status, record) VALUES (?,?,?,?,?,?)", (time.time(), "Why do lakes freeze earlier near Dunlap?", "research", "owner", "done", "{}"))
    assert ev.connect.related("lake near Dunlap freezes earlier")["discussions"][0]["question"].startswith("Why do lakes")


def test_tower_adapter_runs_a_job_and_turns_it_into_claims(ev):
    class T:
        def __init__(self): self.n = 0; self.sent = []
        def __call__(self, p, t):
            self.sent.append(p["op"])
            if p["op"] == "health": return {"status": "ok", "gpu": {"name": "AMD RX 6700"}}
            if p["op"] == "submit": return {"status": "ok", "state": "running"}
            if p["op"] == "status": return {"status": "ok", "state": "done"}
            return {"status": "ok", "result": {"items": [{"kind": "hypothesis", "text": "Cold air froze it.", "confidence": 0.6}, {"kind": "imagination", "text": "ice ghosts", "confidence": 0.1},
                                                         {"kind": "verified", "text": "FACT", "confidence": 1}]}}
    t = T()
    a = ev.adapters.TowerAdapter(post=t, poll_s=0)
    assert a.configured()[0] is False                                         # not trusted yet: nothing is sent
    ev.dream.trust_current(t)
    assert a.configured()[0] and t.sent == ["health"]
    out = json.loads(a.ask("Question: Why did the lake freeze?\n\nContext supplied by the owner: none"))
    assert out["claims"] == ["Cold air froze it."] and out["confidence"] == 0.6      # imagination and fake 'verified' dropped
    t2 = T(); t2.__call__ = None
    bad = ev.adapters.TowerAdapter(post=lambda p, to: {"status": "ok", "gpu": {"name": "SOMEONE ELSE"}}, poll_s=0)
    with pytest.raises(ev.adapters.ProviderError):
        bad.ask("Question: x")
    built = ev.adapters.build({"tower": {"kind": "tower", "enabled": True, "daily_calls": 5}})
    assert isinstance(built["tower"], ev.adapters.TowerAdapter)


def test_accepting_a_candidate_needs_the_pin_and_makes_only_an_inferred_memory(ev):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    ev.pin.set_pin("4821")
    added = []
    app = FastAPI(); ev.routes.register(app, memory_adder=lambda text, conf, src: added.append((text, conf, src)) or 77)
    c, H = TestClient(app), {"x-echo-admin": "1"}
    with ev.store.conn() as cn:
        cn.execute("INSERT INTO candidates (created, text, trust, provenance) VALUES (?,?,?,?)", (time.time(), "Cold snaps freeze shallow lakes first.", "speculative", json.dumps({"providers": ["claude", "tower"], "confidence": 0.9})))
        cn.execute("INSERT INTO candidates (created, text, trust, provenance) VALUES (?,?,?,?)", (time.time(), "Another idea.", "speculative", "{}"))
    assert c.get("/api/evolve/candidates").json()["candidates"][0]["status"] == "awaiting_owner"
    assert c.post("/api/evolve/candidates/1/decide", json={"accept": True, "pin": "4821"}).status_code == 403                 # no admin header
    assert c.post("/api/evolve/candidates/1/decide", headers=H, json={"accept": True, "pin": "0000"}).status_code == 403
    assert added == []
    r = c.post("/api/evolve/candidates/1/decide", headers=H, json={"accept": True, "pin": "4821"}).json()
    assert r["memory_id"] == 77 and "inferred" in r["note"]
    text, conf, src = added[0]
    assert text.startswith("(Unverified research, not told by the owner)") and conf == 0.6 and src.startswith("evolve:unverified:claude,tower")      # never above 0.6, never 'owner:*'
    assert c.post("/api/evolve/candidates/1/decide", headers=H, json={"accept": True, "pin": "4821"}).status_code == 409           # only once
    assert c.post("/api/evolve/candidates/2/decide", headers=H, json={"accept": False, "pin": "4821"}).json()["status"] == "rejected" and len(added) == 1
    nomem = FastAPI(); ev.routes.register(nomem)
    with ev.store.conn() as cn:
        cn.execute("INSERT INTO candidates (created, text, trust, provenance) VALUES (?,?,?,?)", (time.time(), "x idea", "speculative", "{}"))
    assert TestClient(nomem).post("/api/evolve/candidates/3/decide", headers=H, json={"accept": True, "pin": "4821"}).status_code == 409
    assert ev.audit.verify()["ok"] and "4821" not in __import__("re").sub(r'"(?:h|prev)": "[0-9a-f]{64}"', "", ev.paths.AUDIT.read_text())
