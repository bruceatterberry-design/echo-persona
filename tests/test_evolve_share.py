"""Echo raises Echo Evolve findings through the existing curiosity machinery (acceptance test 7)."""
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
    db.execute("INSERT INTO memories VALUES (1,'fact','We used to skate on the frozen lake near Dunlap','confirmed',1,'owner:chat',?,?,'owner',NULL)", (now, now))
    db.execute("INSERT INTO memories_fts(rowid, content) VALUES (1,'We used to skate on the frozen lake near Dunlap')")
    db.commit(); db.close()
    from evolve import config, curiosity, gate, paths, share, store
    return type("E", (), dict(config=config, curiosity=curiosity, gate=gate, paths=paths, share=share, store=store, root=tmp_path))


def done(ev, question="Why did the lakes freeze early this year?", items=None, shared=None):
    items = items if items is not None else [{"kind": "hypothesis", "text": "Persistent cold air froze the lake surface early.", "confidence": 0.7},
                                             {"kind": "imagination", "text": "Winter came to visit.", "confidence": 0.1}]
    with ev.store.conn() as c:
        return c.execute("INSERT INTO queue (created, question, origin, status, result, trust, shared) VALUES (?,?,?,?,?,?,?)",
                         (time.time(), question, "owner", "done", json.dumps({"items": items}), "speculative", shared)).lastrowid


def test_finding_becomes_a_question_framed_as_a_guess_and_linked_to_memory(ev, monkeypatch):
    monkeypatch.setattr(ev.curiosity, "in_quiet", lambda *a, **k: False)
    i = done(ev)
    q = ev.share.questions()
    assert len(q) == 1 and q[0]["id"] == f"dream:evolve-{i}" and q[0]["source"] == "evolve"
    t = q[0]["text"]
    assert "only a guess from my research, not a fact" in t and "Persistent cold air" in t and "Winter came to visit" not in t        # hypotheses only, never imagination
    assert "skate on the frozen lake" in t and "reminded me of something you told me" in t                                           # linked to what the owner told him
    assert t.rstrip().endswith("Does that fit with what you know?")


def test_nothing_is_offered_when_it_should_not_be(ev, monkeypatch):
    monkeypatch.setattr(ev.curiosity, "in_quiet", lambda *a, **k: False)
    done(ev, items=[{"kind": "hypothesis", "text": "weak idea", "confidence": 0.2}])                  # too unsure
    done(ev, question="Another one about the garden soil", shared=time.time())                         # already shared
    assert ev.share.questions() == []
    done(ev, question="A good one about northern lights colours")
    assert len(ev.share.questions()) == 1
    monkeypatch.setattr(ev.curiosity, "in_quiet", lambda *a, **k: True)
    assert ev.share.questions() == []                                                                    # quiet hours
    monkeypatch.setattr(ev.curiosity, "in_quiet", lambda *a, **k: False)
    ev.paths.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    ev.paths.CONFIG.write_text(json.dumps({"share": {"enabled": False}}))
    assert ev.share.questions() == []                                                                    # switched off
    ev.paths.CONFIG.write_text("{}")
    ev.gate.suspend("test")
    assert ev.share.questions() == []                                                                    # suspended/security trip: silent


def test_it_rides_echos_existing_limits_owner_only_and_a_lull(ev, tmp_path, monkeypatch):
    from memory.curiosity import Curiosity
    from memory.store import MemoryStore
    monkeypatch.setattr(ev.curiosity, "in_quiet", lambda *a, **k: False)
    done(ev)
    st = MemoryStore(tmp_path / "echo-mem.sqlite")
    cur = Curiosity(st, True, 30, 2, bank=tmp_path / "none.json", dreams=ev.share.questions)
    t0 = time.time()
    assert cur.maybe_ask("owner", "ok", t0) is None                                   # too few turns
    q = cur.maybe_ask("owner", "that was a good day, thanks.", t0 + 10)               # a lull
    assert q and q["id"].startswith("dream:evolve-") and "only a guess" in q["text"]
    cur.asked(q, t0 + 11)
    assert cur.maybe_ask("owner", "thanks, that's all.", t0 + 60) is None             # pending / 30-minute spacing
    assert cur.next_question() is None or not cur.next_question()["id"].startswith("dream:evolve-")      # never asked twice
    assert Curiosity(MemoryStore(tmp_path / "other.sqlite"), True, 30, 1, bank=tmp_path / "none.json", dreams=ev.share.questions).maybe_ask("loved_one", "thanks", t0) is None   # never the loved one's voice
    assert cur.maybe_ask(None, "anything", t0 + 4000) is None                         # typed without asking: no


def test_only_things_owner_said_are_used_as_the_link(ev, monkeypatch):
    monkeypatch.setattr(ev.curiosity, "in_quiet", lambda *a, **k: False)
    db = sqlite3.connect(ev.root / "data" / "memory.sqlite")
    db.execute("UPDATE memories SET source='photo:abc123' WHERE id=1")              # the only related memory is now a photo description
    db.commit(); db.close()
    done(ev)
    t = ev.share.questions()[0]["text"]
    assert "reminded me of something you told me" not in t and "skate" not in t and t.startswith('While looking into')
