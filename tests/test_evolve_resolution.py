"""Directive Stage 3 step 3.8: entity-resolution candidates and PIN-gated proposals. Synthetic knowledge graph; nothing is ever merged; throwaway test PIN."""
import hashlib
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_evolve_unified import DDL  # noqa: E402

PIN = "4821"
ENT = [  # id, type, name
    (1, "person", "a brother"), (2, "person", "Robert Frost"), (3, "person", "robert"),                      # a short name that fits two people: ambiguous
    (4, "person", "Anna Berg"), (5, "person", "Anna"),                                                          # first_name, shared fact
    (6, "place", "Peoria"), (7, "place", "Dunmore"),                                                             # typo
    (8, "thing", "The Jetsons"), (9, "thing", "Jetsons"),                                                       # punctuation variant, mentioned together
    (10, "person", "Pat"), (11, "place", "Pat's"),                                                          # same name, other type
    (12, "thing", "a man"), (13, "thing", "the man"),                                                           # generic description
    (14, "person", "Mara Lee"), (15, "person", "Mara"),                                                         # conflicting one-answer fact
    (16, "thing", "the loved one's students"),                                                                            # school work by name
    (17, "person", "Zoe"), (18, "person", "Zoe Park"),                                                          # mentioned only in the loved one's school summary
    (19, "person", "Eva"), (20, "person", "Eva Cole"),                                                          # mentioned only in an unknown-owner memory
    (21, "person", "Samuel Jones"), (22, "person", "Sam"),                                                      # alias overlap
    (23, "place", "Riverside"), (24, "place", "Riverside County"), (25, "place", "Riverside Ky"),                        # extension, ambiguous
]


@pytest.fixture()
def Z(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    (tmp_path / "data").mkdir()
    path = tmp_path / "data" / "memory.sqlite"
    db = sqlite3.connect(path)
    db.executescript(DDL)
    now = time.time()
    db.execute("INSERT INTO memories VALUES (1,'memory','A plain note','confirmed',1,'owner:chat',?,?,'owner',NULL,'',NULL)", (now, now))
    db.execute("INSERT INTO memories VALUES (3,'summary','IEP goals for her students','inferred',1,'auto:conversation-summary',?,?,NULL,NULL,'','turns:1-1')", (now, now))
    db.execute("INSERT INTO memories VALUES (4,'knowledge','A poem','learned',1,'learned:2',?,?,NULL,NULL,'',NULL)", (now, now))
    db.execute("INSERT INTO turns (id, role, content, ts, speaker) VALUES (1,'user','x',0,'loved_one')")
    for i, t, n in ENT:
        db.execute("INSERT INTO entities VALUES (?,?,?,NULL,1,?,?,?,'s')", (i, t, n, now, now, now))
        db.execute("INSERT INTO aliases VALUES (?,?)", (i, " ".join(n.lower().replace("'s", "").split())))
    db.execute("INSERT INTO aliases VALUES (21,'sam')")
    for i in (8, 9):                                                            # the two Jetsons are mentioned TOGETHER in memory 1
        db.execute("INSERT INTO relations VALUES ('memory',1,'mentions','entity',?,1,'inferred','t',?)", (i, now))
    for i in range(1, 26):                                                      # everyone else gets a memory of their own (the owner's), so no other pair is "mentioned together"
        if i not in (8, 9, 17, 18, 19, 20):
            db.execute("INSERT INTO memories VALUES (?,'memory','A note',  'confirmed',1,'owner:chat',?,?,'owner',NULL,'',NULL)".replace("  ", " "), (100 + i, now, now))
            db.execute("INSERT INTO relations VALUES ('memory',?,'mentions','entity',?,1,'inferred','t',?)", (100 + i, i, now))
    for i in (17, 18):
        db.execute("INSERT INTO relations VALUES ('memory',3,'mentions','entity',?,1,'inferred','t',?)", (i, now))
    for i in (19, 20):
        db.execute("INSERT INTO relations VALUES ('memory',4,'mentions','entity',?,1,'inferred','t',?)", (i, now))
    F = lambda sid, pred, oid, val: db.execute("INSERT INTO facts (subject_id,predicate,object_id,value,status,confidence,source,span,memory_id,created) VALUES (?,?,?,?,'inferred',0.9,'m','',1,?)", (sid, pred, oid, val, now))  # noqa: E731
    F(4, "likes", None, "tea"); F(5, "likes", None, "tea")                                                      # shared fact
    F(14, "lives_in", 6, None); F(15, "lives_in", 7, None)                                                      # conflicting one-answer fact
    db.commit()
    db.close()
    from evolve import audit, gate, paths, pin, proposals, resolution, store
    paths.ensure()
    pin.set_pin(PIN)
    monkeypatch.setattr(gate, "allowed", lambda: True)
    monkeypatch.setattr(resolution.gate, "allowed", lambda: True)
    return type("Z", (), dict(r=resolution, proposals=proposals, store=store, audit=audit, paths=paths, path=path))


def pair(Z, a, b, viewer="owner", **kw):
    names = {x for x in (a, b)}
    for c in Z.r.find(viewer, Z.path, **kw)["candidates"]:
        if {c["a"]["name"], c["b"]["name"]} == names:
            return c
    return None


def test_name_normalisation(Z):
    n = Z.r.norm_name
    assert n("The Jetsons") == n("Jetsons") == "jetsons" and n("Pat's") == "Pat" and n("Café  Noir!") == "cafe noir" and n("  A  Man ") == "man"
    assert n("the") == "the" and n("") == "" and n(None) == "" and n("O'Brien") == "o brien"


@pytest.mark.parametrize("a,b,expect", [("peoria", "Dunmore", True), ("peoria", "peoriaa", True), ("peoria", "peori", True), ("peoria", "peoria", False), ("peoria", "feorib", False), ("ab", "ac", True), ("peoria", "xeoriax", False)])
def test_one_character_difference(Z, a, b, expect):
    assert Z.r._edit1(a, b) is expect


def test_each_reason_is_recognised(Z):
    reasons = {("The Jetsons", "Jetsons"): "punctuation_variant", ("Peoria", "Dunmore"): "typo", ("Anna Berg", "Anna"): "first_name", ("Pat", "Pat's"): "same_name_other_type",
               ("Samuel Jones", "Sam"): "alias_overlap", ("Riverside", "Riverside County"): "name_extension"}
    for (a, b), reason in reasons.items():
        c = pair(Z, a, b)
        assert c and c["reason"] == reason, (a, b, c and c["reason"])


def test_unrelated_entities_are_not_paired(Z):
    assert pair(Z, "a brother", "Anna Berg") is None and pair(Z, "Peoria", "Pat") is None


def test_scoring_rules(Z):
    assert pair(Z, "Anna Berg", "Anna")["likelihood"] == 0.65 and pair(Z, "Anna Berg", "Anna")["evidence"]["shared_facts"] == 1        # 0.55 + shared fact 0.10
    jets = pair(Z, "The Jetsons", "Jetsons")
    assert jets["likelihood"] == 0.51 and "mentioned together in a memory" in jets["flags"] and jets["proposable"]                      # 0.85 x 0.6
    assert pair(Z, "Peoria", "Dunmore")["likelihood"] == 0.5 and pair(Z, "Peoria", "Dunmore")["proposable"]
    other = pair(Z, "Pat", "Pat's")
    assert other["likelihood"] <= 0.2 and not other["proposable"]


def test_a_conflict_in_a_one_answer_fact_marks_them_as_probably_different(Z):
    c = pair(Z, "Mara Lee", "Mara")
    assert c["evidence"]["conflict"] and any("likely different" in f for f in c["flags"]) and not c["proposable"] and c["likelihood"] < 0.3


def test_a_short_name_that_fits_several_is_ambiguous_not_a_duplicate(Z):
    for other in ("a brother", "Robert Frost"):
        c = pair(Z, "robert", other)
        assert c["likelihood"] == round(0.55 * 0.6, 2) and any("ambiguous" in f for f in c["flags"]) and not c["proposable"]
    f = pair(Z, "Riverside", "Riverside County")
    assert any("ambiguous" in x for x in f["flags"]) and not f["proposable"]


def test_generic_descriptions_are_lowered(Z):
    c = pair(Z, "a man", "the man")
    assert c["reason"] == "punctuation_variant" and "generic description (starts with a/an)" in c["flags"] and c["likelihood"] in (0.42, 0.43) and not c["proposable"]


def test_best_first_and_each_pair_once(Z):
    cs = Z.r.find("owner", Z.path)["candidates"]
    assert [c["likelihood"] for c in cs] == sorted((c["likelihood"] for c in cs), reverse=True)
    keys = [(c["a"]["id"], c["b"]["id"]) for c in cs]
    assert len(keys) == len(set(keys)) and all(a < b for a, b in keys)


# ---------- privacy ----------
def test_school_work_and_unseen_entities_are_withheld_and_counted(Z):
    r = Z.r.find("owner", Z.path)
    shown = {x for c in r["candidates"] for x in (c["a"]["name"], c["b"]["name"])}
    assert "the loved one's students" not in shown and not ({"Zoe", "Zoe Park", "Eva", "Eva Cole"} & shown)
    assert r["withheld_entities"] == 5 and r["visible_entities"] == 20                                    # students, Zoe x2 (the loved one-owned memory), Eva x2 (unknown-owner memory)


def test_loved_one_sees_her_own_entities_and_not_owners(Z):
    assert pair(Z, "Zoe", "Zoe Park", "loved_one") and pair(Z, "Zoe", "Zoe Park") is None
    assert pair(Z, "Anna Berg", "Anna", "loved_one") is None                                                   # mentioned only in a memory that is the owner's


def test_an_approved_sharing_rule_reveals_exactly_that_pair(Z):
    assert pair(Z, "Eva", "Eva Cole") is None
    rule = [{"scope": "memory", "id": "memory:4", "to": "owner"}]
    assert pair(Z, "Eva", "Eva Cole", rules=rule)["reason"] == "first_name" and pair(Z, "Zoe", "Zoe Park", rules=rule) is None


def test_entities_with_no_mentions_are_shown(Z):
    db = sqlite3.connect(Z.path)
    db.execute("INSERT INTO entities VALUES (30,'person','Kim Lowe',NULL,0,1,1,1,'s')")
    db.execute("INSERT INTO entities VALUES (31,'person','Kim',NULL,0,1,1,1,'s')")
    db.execute("INSERT INTO aliases VALUES (30,'kim lowe')")
    db.execute("INSERT INTO aliases VALUES (31,'kim')")
    db.commit()
    db.close()
    assert pair(Z, "Kim Lowe", "Kim") is not None


# ---------- proposals ----------
def pending(Z):
    return Z.store.proposals("pending", 50)


def test_proposals_are_pin_gated_and_say_nothing_is_merged(Z):
    r = Z.r.propose(db_path=Z.path)
    assert r["ok"] and 1 <= len(r["created"]) <= 5
    props = pending(Z)
    assert len(props) == len(r["created"]) and all(p["status"] == "pending" and p["risk_class"] == "low" for p in props)
    assert all(p["title"].startswith("Entity resolution: #") and "NOTHING IS MERGED" in p["solution"] and "Nothing to roll back" in p["rollback"] for p in props)
    titles = " ".join(p["title"] for p in props)
    for blocked in ("Robert", "Riverside", "Mara", "Zoe", "Eva", "students", "Pat"):
        assert blocked not in titles, blocked
    assert "Peoria" in titles or "Anna" in titles


def test_only_proposable_pairs_and_at_most_five(Z):
    assert len(Z.r.propose(max_new=2, db_path=Z.path)["created"]) == 2
    assert len(Z.r.propose(db_path=Z.path)["created"]) <= 5


def test_a_second_run_does_not_duplicate_pending_proposals(Z):
    n1 = len(Z.r.propose(db_path=Z.path)["created"])
    again = Z.r.propose(db_path=Z.path)
    assert again["created"] == [] and len(pending(Z)) == n1 and all(s["why"] in ("already pending", "already decided") for s in again["skipped"])


def test_decided_pairs_are_remembered_and_never_proposed_again(Z):
    Z.r.propose(db_path=Z.path)
    ps = {p["title"]: p["id"] for p in pending(Z)}
    same = next(t for t in ps if "Peoria" in t or "peoria" in t.lower())
    diff = next(t for t in ps if t != same)
    assert Z.proposals.decide(ps[same], True, PIN)["ok"] and Z.proposals.decide(ps[diff], False, PIN)["ok"]
    d = Z.r.decisions()
    assert len(d["same"]) == 1 and len(d["different"]) == 1 and d["same"][0]["a"] < d["same"][0]["b"] and d["different"][0]["a"] < d["different"][0]["b"]
    again = Z.r.propose(db_path=Z.path)
    assert all(c["title"] != same and c["title"] != diff for c in again["created"]) and {s["why"] for s in again["skipped"]} >= {"already decided"}


def test_a_closed_gate_files_nothing(Z, monkeypatch):
    monkeypatch.setattr(Z.r.gate, "allowed", lambda: False)
    assert Z.r.propose(db_path=Z.path)["ok"] is False and pending(Z) == []


# ---------- nothing is ever merged ----------
def snapshot_hash(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {t: hashlib.sha256(repr(db.execute(f"SELECT * FROM {t} ORDER BY 1,2").fetchall()).encode()).hexdigest() for t in ("entities", "aliases", "facts", "relations", "memories")}
    finally:
        db.close()


def test_no_entity_alias_fact_or_memory_is_ever_changed(Z):
    before, mtime = snapshot_hash(Z.path), Z.path.stat().st_mtime_ns
    Z.r.find("owner", Z.path)
    Z.r.propose(db_path=Z.path)
    for p in pending(Z):
        Z.proposals.decide(p["id"], True, PIN)                                                           # even APPROVING every proposal changes nothing in the graph
    assert snapshot_hash(Z.path) == before and Z.path.stat().st_mtime_ns == mtime


def test_there_is_no_merge_code_and_the_pin_is_never_logged(Z):
    src = (Path(__file__).resolve().parents[1] / "evolve" / "resolution.py").read_text().split('"""', 2)[2]
    for bad in ("def merge", "INSERT", "UPDATE", "DELETE", "executescript", "write_text", "memory_adder", "forget("):
        assert bad not in src, bad
    Z.r.propose(db_path=Z.path)
    log = __import__("re").sub(r'"(?:h|prev)": "[0-9a-f]{64}"', "", Z.paths.AUDIT.read_text())
    assert PIN not in log and "resolution.proposed" in log and Z.audit.verify()["ok"]


REAL = Path(__file__).resolve().parents[1] / "data" / "memory.sqlite"


@pytest.mark.skipif(not REAL.is_file(), reason="no memory database here")
def test_real_graph_smoke(Z):
    r = Z.r.find("owner", REAL)
    assert r["entities"] > 100 and r["visible_entities"] + r["withheld_entities"] == r["entities"]
    names = " ".join(c["a"]["name"] + " " + c["b"]["name"] for c in r["candidates"])
    assert "students" not in names.lower() and all(0 <= c["likelihood"] <= 0.95 for c in r["candidates"])
    assert all(c["a"]["id"] < c["b"]["id"] for c in r["candidates"])
