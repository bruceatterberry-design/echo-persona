"""Directive Stage 3 step 3.1: the unified, read-only memory view. Synthetic memory database; no text in records; visibility by owner; the owner's decisions of 2026-11-17."""
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""
M = [  # id, kind, content, status, source, told_by, hidden, people, span
    (1, "memory", "SECRET-OWNER-WORDS I fixed the fence", "confirmed", "owner:recording:a", "owner", None, "", None),
    (2, "memory", "the loved one and I went to the lake", "confirmed", "owner:chat", "owner", None, "the owner, the loved one", None),
    (3, "summary", "LOVED_ONE-SCHOOL IEP goals for her students", "inferred", "auto:conversation-summary", None, None, "", "turns:1-2"),
    (4, "knowledge", "A poem", "learned", "learned:2", None, None, "", None),
    (5, "summary", "A chat both of them had", "inferred", "auto:conversation-summary", None, None, "", "turns:3-4"),
    (6, "memory", "hidden thing", "confirmed", "owner:x", "owner", 1.0, "", None),
    (7, "memory", "Accepted research item", "inferred", "evolve:unverified:3", None, None, "", None),
    (8, "behavior", "We often talk about weather", "inferred", "auto:pattern", None, None, "", None),
    (9, "memory", "Photo caption of a lake", "confirmed", "photo:abc123", "owner", None, "", None),
]


@pytest.fixture()
def U(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    (tmp_path / "data").mkdir()
    db = sqlite3.connect(tmp_path / "data" / "memory.sqlite")
    db.executescript(DDL)
    now = time.time()
    for i, k, c, st, src, tb, hid, ppl, span in M:
        db.execute("INSERT INTO memories VALUES (?,?,?,?,1,?,?,?,?,?,?,?)", (i, k, c, st, src, now - i, now, tb, hid, ppl, span))
    db.executemany("INSERT INTO turns (id, role, content, ts, speaker) VALUES (?,?,?,?,?)", [(1, "user", "x", 0, "loved_one"), (2, "user", "y", 0, "loved_one"), (3, "user", "a", 0, "owner"), (4, "user", "b", 0, "loved_one"), (5, "assistant", "c", 0, None)])
    for i, (t, n) in enumerate([("person", "the owner"), ("person", "the loved one"), ("place", "Lake")], 1):
        db.execute("INSERT INTO entities VALUES (?,?,?,NULL,1,?,?,?,'s')", (i, t, n, now, now, now))
    F = lambda i, s, p, o, st, mid: db.execute("INSERT INTO facts (id,subject_id,predicate,object_id,value,status,confidence,source,span,memory_id,created) VALUES (?,?,?,?,NULL,?,0.9,'memory','',?,?)", (i, s, p, o, st, mid, now))  # noqa: E731
    F(1, 1, "visited", 3, "inferred", 1)       # from the owner's confirmed memory: user_provided by the rule
    F(2, 2, "visited", 3, "inferred", 3)       # from the loved one's school summary: the loved one's
    F(3, 1, "visited", 3, "inferred", 6)       # from a hidden memory: nobody
    F(4, 1, "visited", 3, "inferred", 4)       # from a learned (unknown-owner) memory
    db.executemany("INSERT INTO episodes (id, kind, start, end, first_turn, last_turn, turns, speakers, created) VALUES (?,?,?,?,?,?,?,?,?)",
                   [(1, "conversation", now - 10, now, 1, 2, 2, "owner", now), (2, "conversation", now - 20, now, 3, 4, 2, "owner,loved_one", now), (3, "conversation", now - 30, now, 5, 5, 1, "loved_one", now), (4, "conversation", now - 40, now, 6, 7, 2, None, now)])
    db.execute("INSERT INTO usage VALUES ('memory', 1, 4, ?)", (now,))
    db.commit()
    db.close()
    (tmp_path / "data" / "lessons.json").write_text(json.dumps({"lessons": [{"id": 1, "text": "Keep replies short", "active": True}, {"id": 2, "text": "off", "active": False}]}))
    from evolve import unified
    return type("U", (), dict(u=unified, path=tmp_path / "data" / "memory.sqlite"))


def rids(U, viewer, **kw):
    return {r["rid"] for r in U.u.view(viewer, limit=500, db_path=U.path, **kw)["records"]}


def test_records_carry_no_text_only_ids_and_labels(U):
    blob = json.dumps(U.u.view("owner", limit=500, db_path=U.path))
    for marker in ("SECRET-OWNER-WORDS", "LOVED_ONE-SCHOOL", "Accepted research item", "Keep replies short", "Photo caption of a lake"):
        assert marker not in blob
    r = U.u.view("owner", limit=1, db_path=U.path)["records"][0]
    assert {"rid", "kind", "label", "owner", "audience", "claim_class", "confidence", "provenance", "retention"} <= set(r) and "content" not in r and "text" not in r


def test_each_viewer_sees_only_what_is_theirs(U):
    owner, loved_one, internal = rids(U, "owner"), rids(U, "loved_one"), rids(U, None)
    assert {"memory:1", "memory:2", "memory:7", "memory:9", "fact:1", "episode:1", "memory:5", "episode:2", "lesson:1"} <= owner
    assert "memory:3" not in owner and "fact:2" not in owner and "episode:3" not in owner       # the loved one's school work and the loved one-only conversation
    assert "memory:4" not in owner and "memory:8" not in owner and "episode:4" not in owner      # unknown owner: nobody
    assert "memory:6" not in owner and "fact:3" not in owner                                     # hidden memory and its facts
    assert {"memory:3", "fact:2", "episode:3", "memory:5", "episode:2", "lesson:1"} <= loved_one
    assert not ({"memory:1", "memory:2", "memory:7", "fact:1", "episode:1"} & loved_one)              # none of the owner's
    assert internal == {"memory:5", "episode:2", "lesson:1"}                                     # Echo's own work: only what is meant for both
    assert "memory:4" not in owner | loved_one | internal and "fact:4" not in owner | loved_one | internal


def test_withheld_items_are_counted_by_owner_never_listed(U):
    v = U.u.view("owner", limit=500, db_path=U.path)
    assert v["withheld"]["count"] == sum(v["withheld"]["by_owner"].values()) > 0
    assert set(v["withheld"]["by_owner"]) <= {"loved_one", "unknown"} and v["withheld"]["by_owner"]["loved_one"] >= 3
    c = U.u.counts("owner", db_path=U.path)
    assert c["visible"] + c["withheld"] == c["total"] and c["visible"] == v["total_visible"] and c["withheld"] == v["withheld"]["count"]


def test_claim_classes_follow_owners_rules(U):
    recs = {r["rid"]: r for r in U.u.view("owner", limit=500, db_path=U.path)["records"]}
    assert recs["memory:1"]["claim_class"] == "user_provided" and recs["memory:2"]["claim_class"] == "user_provided"
    assert recs["memory:5"]["claim_class"] == "inferred"
    assert recs["memory:7"]["claim_class"] == "speculative"                                      # accepted research: kept, not verified
    assert recs["fact:1"]["claim_class"] == "user_provided" and recs["fact:1"]["stored_status"] == "inferred"      # rule shown beside the stored class
    assert recs["lesson:1"]["claim_class"] == "user_provided"
    assert all(r["claim_class"] != "verified" for r in recs.values())                            # nothing here is ever verified


def test_retention_classes_include_the_auto_summaries_as_reviewable(U):
    recs = {r["rid"]: r["retention"] for r in U.u.view("owner", limit=500, db_path=U.path)["records"]}
    assert recs["memory:1"] == "permanent" and recs["episode:1"] == "permanent" and recs["lesson:1"] == "permanent"
    assert recs["memory:5"] == "reviewable"                                                      # the owner, 2026-11-17: auto summaries are reviewable
    assert recs["memory:9"] == "reviewable" and recs["memory:7"] == "reviewable" and recs["fact:1"] == "reviewable"
    only = rids(U, "owner", retention="reviewable")
    assert "memory:1" not in only and "memory:5" in only


def test_owner_and_reason_are_always_present_and_unknown_means_nobody(U):
    for r in U.u.build(U.path):
        assert r["owner"] in ("owner", "loved_one", "shared", "echo", "unknown") and r["owner_reason"]
        if r["owner"] == "unknown":
            assert r["audience"] == []
        if r["owner"] == "loved_one":
            assert r["audience"] == ["loved_one"]


def test_text_only_for_those_who_may_see_it(U):
    ok = U.u.text("memory:1", "owner", db_path=U.path)
    assert ok["ok"] and "fence" in ok["text"] and ok["owner"] == "owner"
    for rid, viewer in (("memory:1", "loved_one"), ("memory:1", None), ("memory:3", "owner"), ("memory:3", None), ("memory:4", "owner"), ("fact:2", "owner"), ("memory:6", "owner")):
        r = U.u.text(rid, viewer, db_path=U.path)
        assert not r["ok"] and "text" not in r, (rid, viewer)
    assert U.u.text("memory:3", "loved_one", db_path=U.path)["ok"]
    assert U.u.text("fact:1", "owner", db_path=U.path)["text"] == "the owner visited Lake"
    assert U.u.text("lesson:1", "owner", db_path=U.path)["text"] == "Keep replies short"
    assert "not served" in U.u.text("episode:1", "owner", db_path=U.path)["why"]
    assert not U.u.text("memory:999", "owner", db_path=U.path)["ok"]


def test_an_approved_sharing_rule_opens_one_item_and_its_text(U):
    rule = [{"scope": "memory", "id": "memory:4", "to": "owner"}]
    assert "memory:4" not in rids(U, "owner")
    assert "memory:4" in rids(U, "owner", rules=rule) and "memory:4" not in rids(U, "loved_one", rules=rule)
    assert U.u.text("memory:4", "owner", rules=rule, db_path=U.path)["text"] == "A poem"


def test_pagination_and_newest_first(U):
    v = U.u.view("owner", limit=3, db_path=U.path)
    assert len(v["records"]) == 3 and v["total_visible"] > 3
    created = [r["created"] for r in U.u.view("owner", limit=500, db_path=U.path)["records"] if r["created"]]
    assert created == sorted(created, reverse=True)
    assert U.u.view("owner", limit=3, offset=3, db_path=U.path)["records"][0]["rid"] != v["records"][0]["rid"]


def test_reflective_memory_is_built_and_empty_until_insights_exist(U):
    assert U.u.view("owner", db_path=U.path)["built"]["reflective"] is True
    c = U.u.counts("owner", db_path=U.path)
    assert c["built"]["reflective"] is True and c["by_kind"].get("reflective", 0) == 0


def test_read_only(U):
    src = (Path(__file__).resolve().parents[1] / "evolve" / "unified.py").read_text()
    for bad in ("INSERT", "UPDATE", "DELETE", "write_text", "commit(", "executescript"):
        assert bad not in src, bad
    before = U.path.stat().st_mtime_ns
    U.u.counts("owner", db_path=U.path)
    U.u.view("loved_one", db_path=U.path)
    assert U.path.stat().st_mtime_ns == before


REAL = Path(__file__).resolve().parents[1] / "data" / "memory.sqlite"


@pytest.mark.skipif(not REAL.is_file(), reason="no memory database here")
def test_real_memory_smoke(U):
    c = U.u.counts("owner", db_path=REAL)
    assert c["total"] > 500 and c["visible"] + c["withheld"] == c["total"] and c["by_claim_class"].get("verified", 0) == 0
    v = U.u.view("owner", limit=500, db_path=REAL)
    assert all("owner" in r["audience"] for r in v["records"])                  # everything the owner is shown is meant for him
    assert not any(r["owner"] == "loved_one" for r in v["records"])               # the owner's view never lists the loved one-owned items
    assert not any("content" in r or "text" in r for r in v["records"])


def test_every_record_of_every_kind_carries_every_acceptance_field(U):
    from evolve.orchestrator import reflect
    reflect.add("process", "task:x", "A note about slow runs.", [{"kind": "window", "n": 6, "days": 7}])
    need = {"rid", "kind", "label", "owner", "audience", "owner_reason", "claim_class", "stored_status", "confidence", "provenance", "created", "retention"}
    recs = U.u.build(U.path)
    assert {r["kind"] for r in recs} == {"episodic", "semantic", "procedural", "reflective"}
    for r in recs:
        assert need <= set(r), (r["rid"], need - set(r))
        assert r["owner"] in ("owner", "loved_one", "shared", "echo", "unknown") and r["claim_class"] in ("inferred", "user_provided", "speculative") and r["retention"] in U.u.RETENTION
    mem = {r["rid"]: r for r in recs}
    assert mem["memory:1"]["confidence"] == 1 and any(r["confidence"] is not None for r in recs if r["kind"] == "reflective")
