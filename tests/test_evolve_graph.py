"""Echo Evolve Stage 2: read-only knowledge-graph layer + working-memory snapshot, on a synthetic copy of Echo's real table layout."""
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DDL = """
CREATE TABLE memories (id INTEGER PRIMARY KEY, kind TEXT, content TEXT, status TEXT, confidence REAL, source TEXT, created REAL, updated REAL, told_by TEXT, hidden REAL);
CREATE TABLE entities (id INTEGER PRIMARY KEY, type TEXT, name TEXT, note TEXT, mentions INTEGER DEFAULT 0, first_seen REAL, last_seen REAL, created REAL, by TEXT);
CREATE TABLE aliases (entity_id INTEGER, alias TEXT COLLATE NOCASE, PRIMARY KEY(alias, entity_id));
CREATE TABLE facts (id INTEGER PRIMARY KEY, subject_id INT, predicate TEXT, object_id INT, value TEXT, status TEXT, confidence REAL, source TEXT, span TEXT, memory_id INT, created REAL, retired REAL, precision REAL DEFAULT 0.5);
CREATE TABLE relations (a_type TEXT, a_id INT, rel TEXT, b_type TEXT, b_id INT, weight REAL DEFAULT 1, status TEXT, source TEXT, created REAL, PRIMARY KEY(a_type,a_id,rel,b_type,b_id));
CREATE TABLE conflicts (id INTEGER PRIMARY KEY, a INT, b INT, score REAL, note TEXT DEFAULT '', status TEXT DEFAULT 'open', created REAL);
CREATE TABLE dream_links (a_id INT, b_id INT, weight REAL, created REAL, last_used REAL, uses INT DEFAULT 0, source TEXT, status TEXT DEFAULT 'active');
CREATE TABLE turns (id INTEGER PRIMARY KEY, role TEXT, content TEXT, ts REAL, speaker TEXT, sent TEXT);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    (tmp_path / "data").mkdir()
    db = sqlite3.connect(tmp_path / "data" / "memory.sqlite")
    db.executescript(DDL)
    now = time.time()
    mem = lambda i, c, st="confirmed", hidden=None, by="owner": db.execute("INSERT INTO memories VALUES (?,?,?,?,1,'owner:chat',?,?,?,?)", (i, "fact", c, st, now, now, by, hidden))  # noqa: E731
    mem(1, "the loved one teaches"); mem(2, "the owner lives in Ohio"); mem(3, "the owner lives in Texas"); mem(4, "forgotten thing", hidden=now)
    mem(5, "the loved one's students need IEP goals"); mem(6, "Milo is the loved one's cat"); mem(7, "Milo naps; Zed visits", st="inferred")
    for i, (t, n) in enumerate([("person", "the owner"), ("person", "the loved one"), ("pet", "Milo"), ("place", "Ohio"), ("place", "Texas"), ("person", "Zed"), ("thing", "the loved one's students")], 1):
        db.execute("INSERT INTO entities VALUES (?,?,?,NULL,1,?,?,?,'seed')", (i, t, n, now, now, now))
    db.execute("INSERT INTO aliases VALUES (2,'Mrs A')")
    F = lambda sid, p, oid, val, st, mid, span="": db.execute("INSERT INTO facts (subject_id,predicate,object_id,value,status,confidence,source,span,memory_id,created) VALUES (?,?,?,?,?,0.9,'memory',?,?,?)", (sid, p, oid, val, st, span, mid, now))  # noqa: E731
    F(3, "pet_of", 2, None, "inferred", 6)           # Milo pet_of the loved one (inferred)
    F(2, "married_to", 1, None, "confirmed", 1)      # the loved one married_to the owner (confirmed)
    F(1, "lives_in", 4, None, "inferred", 2)
    F(1, "lives_in", 5, None, "inferred", 3)         # contradiction
    F(2, "teaches", 7, None, "inferred", 5, "the loved one's students")   # private
    F(2, "likes", None, "secret", "inferred", 4)     # from a hidden memory
    for mid, eid in ((7, 3), (7, 6)):
        db.execute("INSERT INTO relations VALUES ('memory',?, 'mentions','entity',?,1,'inferred','t',?)", (mid, eid, now))
    db.execute("INSERT INTO conflicts (a,b,score,note,created) VALUES (1,2,0.5,'x',?)", (now,))
    db.execute("INSERT INTO conflicts (a,b,score,note,created) VALUES (5,6,0.5,'private',?)", (now,))
    db.commit(); db.close()
    from evolve import graph, working, store, ro
    return type("E", (), dict(graph=graph, working=working, store=store, ro=ro, root=tmp_path))


def test_read_only_cannot_write(env):
    c = env.ro.open_ro()
    with pytest.raises(sqlite3.OperationalError):
        c.execute("DELETE FROM memories")
    with pytest.raises(sqlite3.OperationalError):
        c.execute("INSERT INTO meta VALUES ('x','y')")


def test_find_alias_and_claim_classes(env):
    g = env.graph.Graph()
    assert g.find("mrs a")[0]["name"] == "the loved one" and g.find("zzz") == []
    facts = {(f["predicate"], f["claim"]) for f in g.facts_of(2)}
    # pet_of is stored `inferred` but was read from a memory the owner confirmed: the owner's rule (2026-11-17) shows it as user_provided, and the stored class stays visible beside it
    assert ("married_to", "user_provided") in facts and ("pet_of", "user_provided") in facts
    pet = next(f for f in g.facts_of(2) if f["predicate"] == "pet_of")
    assert pet["stored_claim"] == "inferred" and pet["claim_basis"] == "read from a memory a person confirmed"
    assert not any(f["predicate"] in ("teaches", "likes") for f in g.facts_of(2))      # private + hidden-memory facts left out
    assert g.find("the loved one's students") == []                                             # private entity not findable
    f = next(f for f in g.facts_of(2) if f["predicate"] == "married_to")
    assert f["told_by"] == "owner" and f["memory_status"] == "confirmed"               # provenance of the supporting memory


def test_path_takes_weakest_class_and_comention_is_inferred(env):
    g = env.graph.Graph()
    p = g.path(3, 1)                       # Milo -> the loved one (user_provided, from a confirmed memory) -> the owner (user_provided)
    assert p["length"] == 2 and p["claim"] == "user_provided" and [h["to"] for h in p["hops"]] == ["the loved one", "the owner"]
    m = g.path(6, 2)                       # Zed -> Milo (only mentioned together: inferred) -> the loved one (user_provided): the path is only as strong as its weakest hop
    assert m["claim"] == "inferred" and [h["claim"] for h in m["hops"]] == ["inferred", "user_provided"]
    assert g.path(2, 1)["claim"] == "user_provided"
    z = g.path(6, 3)                       # Zed - Milo: only mentioned together
    assert z["length"] == 1 and z["claim"] == "inferred" and "mentioned together" in z["hops"][0]["via"]
    assert g.path(6, 5, max_depth=1) is None


def test_nothing_is_verified_automatically_but_verification_upgrades(env):
    g = env.graph.Graph()
    assert g.stats()["claims_by_class"]["verified"] == 0
    with env.store.conn() as c:
        c.execute("INSERT INTO verifications (kind,item_id,by,evidence,at) VALUES ('fact',1,'test','doc',0)")
    g2 = env.graph.Graph()
    assert next(f for f in g2.facts_of(3) if f["id"] == 1)["claim"] == "verified"


def test_contradictions_reported_not_resolved(env):
    g = env.graph.Graph()
    cs = g.contradictions()
    diff = [c for c in cs if c["kind"] == "different_answers"]
    assert len(diff) == 1 and diff[0]["subject"] == "the owner" and {a["value"] for a in diff[0]["answers"]} == {"Ohio", "Texas"}
    flagged = [c for c in cs if c["kind"] == "flagged_memories"]
    assert [c["memories"] for c in flagged] == [[1, 2]]        # the pair involving the loved one's school work is excluded
    assert g.db.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 6        # nothing removed or changed


def test_working_snapshot(env):
    now = time.time()
    st = {"saved_at": now - 5, "focus": {"memory_ids": [1, 2], "entities": ["the loved one"]}, "last_turn": {"at": now - 10},
          "dialogue": {"turn": 7, "session_id": "s-1", "mode": "conversation", "speaker": {"name": "owner"},
                       "threads": [{"state": "active", "label": "trellis"}] + [{"state": "suspended", "label": str(i)} for i in range(19)],
                       "questions": [{"state": "open", "asked_by": "echo"}] * 20}}
    (env.root / "data" / "state.json").write_text(json.dumps(st))
    db = sqlite3.connect(env.root / "data" / "memory.sqlite")
    db.executemany("INSERT INTO turns (id,role,content,ts) VALUES (?,?,?,?)", [(i, "user", "x", now) for i in range(1, 7)])
    db.execute("INSERT INTO meta VALUES ('window_from','3')"); db.commit(); db.close()
    s = env.working.snapshot(env.root, now)
    assert s["conversation"]["active_thread"] == "trellis" and s["conversation"]["threads"]["suspended"] == 19
    assert s["unresolved_questions"]["open"] == 20 and s["unresolved_questions"]["at_cap"] and s["parts"]["dialogue"]["caps_full"]
    assert s["window"]["turns_in_view"] == 4 and s["fresh"]["last_turn"] and s["reasoning_context"]["stored"] is False
    assert "text" not in json.dumps(s["conversation"])                     # ids/labels/counts only
    assert env.working.snapshot(env.root / "nowhere")["parts"]["memory_db"]["available"] is False       # never raises


# ---------- the owner's fact-trust rule (2026-11-17) ----------
def test_memory_trust_matrix(env):
    t = env.graph.memory_trust
    assert t("confirmed", "owner", "") == "user_provided" and t("confirmed", "loved_one", "") == "user_provided"
    assert t("confirmed", None, "owner:correction") == "user_provided" and t("confirmed", None, "loved_one:panel") == "user_provided"
    assert t("inferred", "owner", "owner:chat") == "inferred"                     # not confirmed
    assert t("learned", "owner", "learned:3") == "inferred"                       # a learned document is not a person's own statement
    assert t("confirmed", None, "auto:conversation-summary") == "inferred"        # confirmed by nobody in particular
    assert t("confirmed", None, "evolve:unverified:7") == "inferred"              # accepted research is not a person's own words
    assert t(None, None, None) == "inferred"


def test_derived_class_is_shown_beside_the_stored_one_and_changes_nothing(env):
    g = env.graph.Graph()
    f = next(f for f in g.facts_of(3) if f["predicate"] == "pet_of")
    assert (f["claim"], f["stored_claim"]) == ("user_provided", "inferred")
    stored = env.ro.open_ro().execute("SELECT status FROM facts WHERE predicate='pet_of'").fetchone()[0]
    assert stored == "inferred"                                                   # the database is untouched
    s = g.stats()
    assert s["claims_by_class"]["user_provided"] > s["stored_claims_by_class"]["user_provided"] and "the owner" in s["rule"]
    assert sum(s["claims_by_class"].values()) == sum(s["stored_claims_by_class"].values())     # every fact is counted once in each view


def test_a_fact_from_an_unconfirmed_memory_stays_inferred_and_verified_wins(env):
    g = env.graph.Graph()
    assert all(f["claim"] == "inferred" for f in g.facts_of(6))                  # Zed appears only in memory 7 (inferred): nothing rises above inferred
    g._ver = {("fact", 1)}                                                        # fact 1 = Milo pet_of the loved one: an explicit verification record wins over everything
    f = next(f for f in g.facts_of(2) if f["id"] == 1)
    assert f["claim"] == "verified" and f["stored_claim"] == "verified"


def test_contradictions_report_effective_and_stored_class(env):
    g = env.graph.Graph()
    d = next(c for c in g.contradictions() if c["kind"] == "different_answers")
    assert {a["claim"] for a in d["answers"]} == {"user_provided"} and {a["stored_claim"] for a in d["answers"]} == {"inferred"}
    assert d["claim"] == "user_provided"


# ---------------------------------------------------------------- Phase 7: temporal edges, similarity links, discoveries (derived, read-only, synthetic data)
def _extend(env):
    import array, math
    db = sqlite3.connect(env.root / "data" / "memory.sqlite")
    db.executescript("CREATE TABLE vectors (memory_id INTEGER PRIMARY KEY, model TEXT, updated REAL, vec BLOB);"
                     "CREATE TABLE insights (id INTEGER PRIMARY KEY, text TEXT, refs TEXT, state TEXT, approved REAL, approved_by TEXT);")
    unit = lambda *x: array.array("f", [c / math.sqrt(sum(y * y for y in x)) for c in x]).tobytes()      # noqa: E731
    for mid, v in ((2, (1, 0, 0)), (3, (0.99, 0.14, 0)), (6, (0, 1, 0)), (7, (0.95, 0.31, 0)), (4, (1, 0, 0)), (5, (1, 0.05, 0))):          # 4 is hidden, 5 is private
        db.execute("INSERT INTO vectors VALUES (?,?,?,?)", (mid, "m", 0, unit(*v)))
    t = time.time()
    db.execute("UPDATE memories SET created=? WHERE id=6", (t - 200,)); db.execute("UPDATE memories SET created=? WHERE id=7", (t - 100,))
    for mid, eid in ((6, 3), (4, 3), (5, 3)):
        db.execute("INSERT OR IGNORE INTO relations VALUES ('memory',?, 'mentions','entity',?,1,'inferred','t',?)", (mid, eid, t))
    db.execute("INSERT INTO dream_links (a_id,b_id,weight,created,source) VALUES (2,3,0.5,?, 'dream:d1')", (t,))
    db.execute("INSERT INTO dream_links (a_id,b_id,weight,created,source) VALUES (2,5,0.5,?, 'dream:d2')", (t,))                             # touches a private memory
    db.execute("INSERT INTO insights VALUES (1,'Milo and the cat visits seem to cluster around quiet evenings.','[3,6]','approved',?, 'owner')", (t,))
    db.execute("INSERT INTO insights VALUES (2,'An unapproved thought about Ohio.','[2,3]','evaluated',NULL,NULL)")
    db.commit(); db.close()


def test_timeline_orders_by_the_memories_own_time_and_hides_private_and_forgotten(env):
    _extend(env)
    g = env.graph.Graph()
    tl = g.timeline(3)                                                  # Milo: memory 6 (older), 7 (newer); 4 is hidden, 5 is private
    assert [x["memory_id"] for x in tl] == [6, 7] and tl[0]["after"] is None and tl[1]["after"] == 6
    o = g.order(3, 6)                                                   # Milo first heard in memory 6, Zed only in memory 7
    assert o["first"] == "Milo" and o["then"] == "Zed" and "not when things happened" in o["basis"] and o["claim"] == "inferred"
    assert g.order(3, 4) is None                                        # Ohio is never mentioned in a visible memory: no ordering is invented


def test_similar_uses_stored_meaning_vectors_and_never_lists_hidden_or_private(env):
    _extend(env)
    g = env.graph.Graph()
    s = g.similar(2, k=5)
    assert [x["memory_id"] for x in s] == [3, 7] and s[0]["similarity"] >= s[1]["similarity"] and all(x["claim"] == "inferred" for x in s)
    assert 4 not in [x["memory_id"] for x in s] and 5 not in [x["memory_id"] for x in s] and 6 not in [x["memory_id"] for x in s]
    assert g.similar(4) == [] and g.similar(999) == []                  # hidden memory or none: nothing
    assert [x["memory_id"] for x in g.similar(2, min_sim=0.99)] == [3]  # the floor is honoured


def test_discoveries_are_shown_in_place_as_speculation_and_only_when_approved(env):
    _extend(env)
    g = env.graph.Graph()
    d = g.discoveries()
    kinds = sorted((x["kind"], tuple(x["memories"])) for x in d)
    assert kinds == [("dream_link", (2, 3)), ("insight", (3, 6))] and all(x["claim"] == "speculative" for x in d)       # the private link and the unapproved insight are absent
    assert next(x for x in d if x["kind"] == "insight")["approved_by"] == "owner"
    with pytest.raises(sqlite3.OperationalError):                      # still read-only: viewing discoveries copied nothing into any store
        env.ro.open_ro().execute("INSERT INTO relations VALUES ('memory',1,'x','entity',1,1,'i','t',0)")


def test_old_database_without_vectors_or_insights_degrades_quietly(env):
    g = env.graph.Graph()
    assert g.similar(2) == []                                             # no vectors table at all
    assert g.discoveries() == []                                          # no links, no insights table
