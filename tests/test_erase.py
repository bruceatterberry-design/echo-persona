"""11-17 (the owner: yes to a real erase): forgetting hides, erasing deletes every copy of the text in the database."""
from fastapi.testclient import TestClient

from core.config import PersonaConfig
from core.llm import EchoBackend
from core.server import create_app
from memory.store import Memory, MemoryStore


def make(tmp_path):
    store = MemoryStore(tmp_path / "m.sqlite")
    m, _ = store.add(Memory(content="Pickled herring is the secret ingredient of Grandma's stew.", status="confirmed", confidence=0.9, source="t"))
    store.db.execute("INSERT INTO vectors(memory_id, model, dim, vec, updated) VALUES (?, 'm', 1, x'00', 0)", (m.id,)) if _vec_cols(store) else None
    store.db.commit()
    return store, m


def _vec_cols(store):
    return {r[1] for r in store.db.execute("PRAGMA table_info(vectors)")} >= {"memory_id", "model", "dim", "vec", "updated"}


def test_only_hidden_can_be_erased(tmp_path):
    store, m = make(tmp_path)
    assert store.erase(m.id) is None                      # still in use: refused
    assert store.get(m.id) is not None


def test_erase_removes_every_copy_of_the_text(tmp_path):
    store, m = make(tmp_path)
    store.update(m.id, content="Pickled herring is the secret ingredient of Grandma's famous stew.")   # an edit leaves old text in history
    store.forget(m.id)
    res = store.erase(m.id)
    assert res["erased"] == m.id and res["removed"]["memory"] == 1 and res["removed"]["history"] >= 1
    assert store._row(m.id) is None
    blob = " ".join(str(tuple(r)) for t in ("memories", "versions", "memories_fts") for r in store.db.execute(f"SELECT * FROM {t}"))
    assert "herring" not in blob.lower()
    assert store.db.execute("SELECT COUNT(*) FROM versions WHERE item_id=? AND action='erase'", (m.id,)).fetchone()[0] == 1   # tombstone, no text


def test_erase_endpoint_needs_confirm_and_hidden(tmp_path):
    store, m = make(tmp_path)
    c = TestClient(create_app(PersonaConfig(), EchoBackend(), store))
    assert c.post(f"/api/memory/{m.id}/erase", json={}).status_code == 400
    assert c.post(f"/api/memory/{m.id}/erase", json={"confirm": m.id}).status_code == 404   # not forgotten yet
    assert c.delete(f"/api/memory/{m.id}").status_code == 200
    r = c.post(f"/api/memory/{m.id}/erase", json={"confirm": m.id})
    assert r.status_code == 200 and "backup" in " ".join(r.json()["not_touched"])
    assert store._row(m.id) is None
