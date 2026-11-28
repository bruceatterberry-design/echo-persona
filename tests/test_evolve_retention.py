"""Directive Stage 3 steps 3.7 (retention DRY RUN) and 3.9 (redundancy). Synthetic memory database. Nothing is ever applied; nothing is written."""
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
DAY = 86400.0
NOW = 2_000_000_000.0

DDL = """
CREATE TABLE memories (id INTEGER PRIMARY KEY, kind TEXT, content TEXT, status TEXT, confidence REAL, source TEXT, created REAL, updated REAL, told_by TEXT, hidden REAL, people TEXT, span TEXT);
CREATE TABLE entities (id INTEGER PRIMARY KEY, type TEXT, name TEXT, note TEXT, mentions INTEGER DEFAULT 0, first_seen REAL, last_seen REAL, created REAL, by TEXT);
CREATE TABLE aliases (entity_id INTEGER, alias TEXT COLLATE NOCASE, PRIMARY KEY(alias, entity_id));
CREATE TABLE facts (id INTEGER PRIMARY KEY, subject_id INT, predicate TEXT, object_id INT, value TEXT, status TEXT, confidence REAL, source TEXT, span TEXT, memory_id INT, created REAL, retired REAL, precision REAL DEFAULT 0.5);
CREATE TABLE relations (a_type TEXT, a_id INT, rel TEXT, b_type TEXT, b_id INT, weight REAL DEFAULT 1, status TEXT, source TEXT, created REAL);
CREATE TABLE conflicts (id INTEGER PRIMARY KEY, a INT, b INT, score REAL, note TEXT DEFAULT '', status TEXT DEFAULT 'open', created REAL);
CREATE TABLE dream_links (a_id INT, b_id INT, weight REAL, created REAL, last_used REAL, uses INT DEFAULT 0, source TEXT, status TEXT DEFAULT 'active');
CREATE TABLE turns (id INTEGER PRIMARY KEY, role TEXT, content TEXT, ts REAL, speaker TEXT, sent TEXT);
CREATE TABLE episodes (id INTEGER PRIMARY KEY, kind TEXT, start REAL, end REAL, first_turn INT, last_turn INT, turns INT, speakers TEXT, summary TEXT, created REAL);
CREATE TABLE usage (item_type TEXT, item_id INT, retrieved INT, last REAL, PRIMARY KEY(item_type, item_id));
CREATE TABLE priority (item_type TEXT, item_id INT, score REAL, parts TEXT, updated REAL, PRIMARY KEY(item_type, item_id));
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


def add_mem(db, i, kind, content, status, source, told_by, age_days, hidden=None, span=None):
    db.execute("INSERT INTO memories VALUES (?,?,?,?,1,?,?,?,?,?,'',?)", (i, kind, content, status, source, NOW - age_days * DAY, NOW, told_by, hidden, span))


@pytest.fixture()
def R(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    (tmp_path / "data").mkdir()
    p = tmp_path / "data" / "memory.sqlite"
    db = sqlite3.connect(p)
    db.executescript(DDL)
    db.executemany("INSERT INTO turns (id, role, content, ts, speaker) VALUES (?,?,?,?,?)", [(1, "user", "a", 0, "owner"), (2, "user", "b", 0, "loved_one")])
    # permanent: the owner's own recording, very old, never used, low priority: must NEVER be a candidate
    add_mem(db, 1, "memory", "I built the fence behind the old barn last spring", "confirmed", "owner:recording:a", "owner", 400)
    # reviewable summaries (the owner only spoke in turns 1-1)
    add_mem(db, 2, "summary", "Talked about the garden and the fence plans for spring", "inferred", "auto:conversation-summary", None, 200, span="turns:1-1")   # old, unused, low priority -> candidate
    add_mem(db, 3, "summary", "Talked about fishing at the lake with the family", "inferred", "auto:conversation-summary", None, 200, span="turns:1-1")      # old but used recently -> protected
    add_mem(db, 4, "summary", "Talked about the weather and the tomatoes today", "inferred", "auto:conversation-summary", None, 200, span="turns:1-1")        # old, unused but HIGH priority -> protected
    add_mem(db, 5, "summary", "Talked about the new radio and the antenna", "inferred", "auto:conversation-summary", None, 10, span="turns:1-1")               # young -> protected
    add_mem(db, 6, "summary", "IEP goals for her students were reviewed", "inferred", "auto:conversation-summary", None, 200, span="turns:2-2")               # the loved one's school work: the loved one's, old, unused
    add_mem(db, 7, "memory", "Photo of a lake at sunset", "confirmed", "photo:abc", "owner", 120)                                                              # reviewable photo caption, old
    add_mem(db, 8, "summary", "Talked about the garden and the fence plans for spring too", "inferred", "auto:conversation-summary", None, 190, span="turns:1-1")  # near duplicate of #2
    db.executemany("INSERT INTO priority VALUES ('memory', ?, ?, '{}', 0)", [(1, 0.2), (2, 0.2), (3, 0.2), (4, 0.9), (5, 0.2), (6, 0.2), (7, 0.2), (8, 0.3)])
    db.execute("INSERT INTO usage VALUES ('memory', 3, 5, ?)", (NOW - 5 * DAY,))
    db.execute("INSERT INTO usage VALUES ('memory', 1, 40, ?)", (NOW - 1 * DAY,))
    db.commit()
    db.close()
    from evolve import redundancy, retention, unified
    return type("R", (), dict(ret=retention, red=redundancy, u=unified, path=p))


def dry(R, viewer="owner", **kw):
    return R.ret.dry_run(viewer, now=NOW, db_path=R.path, **kw)


def test_there_is_no_way_to_apply_it(R):
    d = dry(R)
    assert d["applies"] is False and "none applied" in d["action"]
    src = (Path(__file__).resolve().parents[1] / "evolve" / "retention.py").read_text()
    for bad in ("def apply", "def archive", "forget(", "INSERT", "UPDATE", "DELETE", "write_text", "commit("):
        assert bad not in src, bad
    before = R.path.stat().st_mtime_ns
    dry(R)
    R.red.report("owner", db_path=R.path)
    assert R.path.stat().st_mtime_ns == before


def test_permanent_items_are_never_candidates_however_old(R):
    d = dry(R, policy={"min_age_days": 1, "unused_days": 0, "max_priority": 1.0})
    assert "memory:1" not in d["candidates"]["sample"]
    assert d["classes"]["permanent"] >= 1


def test_candidates_need_age_disuse_and_low_priority_and_the_rest_say_why(R):
    d = dry(R, policy={"max_priority": 0.5})
    assert set(d["candidates"]["sample"]) == {"memory:2", "memory:7", "memory:8"}             # old + unused + low priority (7 = old photo caption, 8 = old summary)
    assert d["protected_because"] == {"used recently": 1, "important to Echo": 1, "too young": 1}
    assert d["candidates"]["by_source"]["auto:conversation-summary"] == 2 and d["candidates"]["by_source"]["photo:abc"] == 1


def test_the_auto_summaries_are_reviewable_per_owners_decision(R):
    assert dry(R)["classes"]["reviewable"] >= 6 and R.u.retention_class("summary", "inferred", "auto:conversation-summary") == "reviewable"


def test_default_importance_cutoff_is_echos_own_25th_percentile(R):
    p = dry(R)["policy"]["max_priority"]
    assert p == 0.2                                                                               # sorted scores [.2 x6, .3, .9]: index int(8*.25)=2 -> 0.2


def test_loved_one_owned_items_are_counted_never_listed_for_owner(R):
    d = dry(R, policy={"max_priority": 0.5})
    assert "memory:6" not in d["candidates"]["sample"] and d["reviewable"]["withheld"] == 1
    dl = dry(R, "loved_one", policy={"max_priority": 0.5})
    assert dl["candidates"]["sample"] == ["memory:6"] and dl["reviewable"]["withheld"] >= 4


def test_sensitivity_never_increases_with_age_and_earliest_date_is_reported(R):
    s = [x["candidates"] for x in dry(R, policy={"max_priority": 0.5})["sensitivity"]]
    assert s == sorted(s, reverse=True)
    young = dry(R, policy={"min_age_days": 400, "max_priority": 0.5})
    assert young["candidates"]["count"] == 0 and young["days_until_anything_could_qualify"] == 200.0       # oldest reviewable the owner item is 200 days old


def test_unused_window_boundary(R):
    assert "memory:3" not in dry(R, policy={"max_priority": 0.5, "unused_days": 60})["candidates"]["sample"]      # used 5 days ago
    assert "memory:3" in dry(R, policy={"max_priority": 0.5, "unused_days": 3})["candidates"]["sample"]          # but not within the last 3


# ---------- redundancy ----------
def test_never_retrieved_share_and_where_it_sits(R):
    r = R.red.report("owner", db_path=R.path)
    assert r["withheld"] == 1 and r["memories_listed"] == 7
    assert r["never_retrieved"]["count"] == 5 and r["never_retrieved"]["by_retention"] == {"reviewable": 5}        # 1 (permanent) and 3 were retrieved
    assert r["never_retrieved"]["share"] == round(5 / 7, 3) and "recordings" in r["note"]


def test_retrieval_concentration(R):
    r = R.red.report("owner", db_path=R.path)["retrieval"]
    assert r["total"] == 45 and r["memories_ever_retrieved"] == 2 and r["top10_share"] == 1.0 and r["median_when_used"] == 40


def test_near_duplicates_are_found_within_a_kind_only(R):
    r = R.red.report("owner", db_path=R.path, near_dup=0.7)
    assert [(a, b) for a, b, j in r["near_duplicates"]["pairs"]] == [("memory:2", "memory:8")] and r["near_duplicates"]["pairs"][0][2] >= 0.7
    assert R.red.report("owner", db_path=R.path, near_dup=0.99)["near_duplicates"]["count"] == 0


def test_restricted_memories_are_never_compared_or_listed(R):
    r = R.red.report("owner", db_path=R.path, near_dup=0.1)
    assert all("memory:6" not in (a, b) for a, b, _ in r["near_duplicates"]["pairs"])
    rl = R.red.report("loved_one", db_path=R.path)
    assert rl["memories_listed"] == 1 and rl["withheld"] == 7


REAL = Path(__file__).resolve().parents[1] / "data" / "memory.sqlite"


@pytest.mark.skipif(not REAL.is_file(), reason="no memory database here")
def test_real_memory_smoke(R):
    d = R.ret.dry_run("owner", db_path=REAL)
    assert d["applies"] is False and d["classes"]["permanent"] > 0 and d["classes"]["reviewable"] > 0
    assert len(d["candidates"]["sample"]) <= min(d["candidates"]["count"], 20) and d["reviewable"]["total"] == d["reviewable"]["listed_for_viewer"] + d["reviewable"]["withheld"]
    r = R.red.report("owner", db_path=REAL)
    assert 0 <= r["never_retrieved"]["share"] <= 1 and r["memories_listed"] + r["withheld"] > 400
