"""Dialogue state manager, durable unresolved questions (Phase 7): a read-only view over gaps, waiting goals and dream questions; survives restarts; leaves the loved one's and private items out."""
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
NOW = 1_800_000_000.0


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    (tmp_path / "data" / "dream-bridge").mkdir(parents=True)
    from memory.gaps import Gaps
    g = Gaps(tmp_path / "data" / "learning.sqlite")                         # the REAL gap store, filled the way Echo fills it
    g.note("general", "What is Omar's favorite color?", "owner", NOW - 3 * 86400)
    g.note("general", "What is Omar's favorite color?", "owner", NOW - 86400)
    g.note("personal", "Who is Omar's doctor?", "owner", NOW - 2 * 86400)
    g.note("general", "Where should the loved one park at the school?", "loved_one", NOW - 86400)         # only the loved one asked: not the owner's list
    db = sqlite3.connect(tmp_path / "data" / "goals.sqlite")
    db.execute("CREATE TABLE goals (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, who TEXT NOT NULL, phrase TEXT NOT NULL, created REAL NOT NULL, due REAL, last_mentioned REAL NOT NULL, "
               "last_prompted REAL, prompts INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'open', rule TEXT NOT NULL, closed_at REAL)")
    for i, (k, who, ph, st) in enumerate([("waiting", "owner", "waiting on the plumber's call", "open"), ("project", "owner", "sanding the fence", "open"),
                                          ("waiting", "loved_one", "waiting on the IEP meeting", "open"), ("waiting", "owner", "an old thing", "done")], 1):
        db.execute("INSERT INTO goals VALUES (?,?,?,?,?,NULL,?,NULL,0,?,'r',NULL)", (i, k, who, ph, NOW - 5 * 86400, NOW - 86400, st))
    db.commit(); db.close()
    dq = sqlite3.connect(tmp_path / "data" / "dream-bridge" / "proposals.sqlite")
    dq.execute("CREATE TABLE dream_questions (proposal_id TEXT PRIMARY KEY, text TEXT NOT NULL, queued REAL NOT NULL)")
    dq.execute("INSERT INTO dream_questions VALUES ('p1','Does the cat nap more when it rains?',?)", (NOW - 7 * 86400,))
    dq.commit(); dq.close()
    from evolve import unresolved
    return unresolved, tmp_path


def test_unified_view_counts_and_leaves_out_loved_one_and_closed_items(world):
    u, root = world
    r = u.collect(root, NOW)
    assert r["counts"] == {"gap": 2, "waiting": 1, "dream": 1} and r["total"] == 4
    texts = [i["text"] for i in r["items"]]
    assert "What is Omar's favorite color?" in texts and "waiting on the plumber's call" in texts and "Does the cat nap more when it rains?" in texts
    assert not any("park" in t or "IEP" in t or "old thing" in t or "sanding" in t for t in texts)      # the loved one's, closed, and non-waiting goals are not listed
    top = r["items"][0]
    assert top["kind"] == "gap" and top["times"] == 2 and top["open_days"] == 3.0                        # most asked first, with how long it has been open
    assert r["oldest_open_days"] == 7.0 and "nothing is written" in r["note"].lower()


def test_it_survives_a_restart_because_the_stores_are_the_source(world):
    u, root = world
    first = u.collect(root, NOW)
    import importlib
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]                                                                            # a "restart": nothing is held in memory
    again = importlib.import_module("evolve.unresolved").collect(root, NOW)
    assert again["items"] == first["items"] and again["counts"] == first["counts"]


def test_it_is_read_only_and_a_missing_store_is_quiet(world, tmp_path):
    u, root = world
    with pytest.raises(sqlite3.OperationalError):
        u._ro(root / "data" / "learning.sqlite").execute("DELETE FROM gaps")
    empty = u.collect(tmp_path / "nothing", NOW)
    assert empty == {"counts": {"gap": 0, "waiting": 0, "dream": 0}, "total": 0, "oldest_open_days": None, "items": [], "note": empty["note"]}
