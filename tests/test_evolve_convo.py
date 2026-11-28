"""Echo Evolve Stage 3: conversation measures with known answers, baseline comparison, proposals, PIN-gated approval."""
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def ev(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import convo, pin, proposals, store, audit, paths, routes
    return type("E", (), dict(convo=convo, pin=pin, proposals=proposals, store=store, audit=audit, paths=paths, routes=routes, root=tmp_path))


def conv(replies, user="Tell me about the garden"):
    t = []
    for r in replies:
        t += [{"role": "user", "content": user, "ts": 1.0}, {"role": "assistant", "content": r, "ts": 2.0}]
    return t


VARIED = [f"The tomato number {i} needs sun and water on {d}." for i, d in enumerate("monday tuesday wednesday thursday friday saturday sunday".split() * 6)] * 1
REPEAT = ["Sure, you could try adjusting the thermostat setting for comfort."] * 40


def test_repetitive_conversation_is_detected_with_known_numbers(ev):
    m = ev.convo.measure(conv(REPEAT))
    assert m["enough"] and m["opener_reuse"] == 1.0 and m["near_duplicates"] == 1.0
    assert m["acknowledgment_openers"] == 1.0 and m["replies_with_repeated_phrase"] == 1.0
    assert any("adjusting" in p["phrase"] for p in m["repeated_phrases"])
    assert m["user_repeated_themselves"] > 0.9                          # the same user message every turn


def test_varied_conversation_scores_clean(ev):
    import random
    rnd = random.Random(3)
    syl = ["ka", "to", "mi", "re", "lu", "pa", "so", "ne", "vi", "do"]
    texts = [" ".join("".join(rnd.choice(syl) for _ in range(3)) for _ in range(9)) for _ in range(40)]
    m = ev.convo.measure(conv(texts, user="x"), None)
    assert m["opener_reuse"] < 0.1 and m["near_duplicates"] == 0.0 and m["acknowledgment_openers"] == 0.0 and m["repeated_phrases"] == []


def test_too_few_replies_is_not_enough_and_makes_no_proposals(ev):
    m = ev.convo.measure(conv(REPEAT[:5]))
    assert not m["enough"] and ev.convo.proposals_from(m) == []
    assert ev.convo.compare(m, m)["comparable"] is False


def test_loved_one_school_work_is_excluded(ev):
    t = conv(["Her IEP goals for the classroom are ready."] * 40) + conv(["Fine thanks."] * 3)
    assert ev.convo.measure(t)["replies"] == 3


def test_length_and_latency(ev):
    long = " ".join(["word"] * 120)
    m = ev.convo.measure(conv([long] * 35, user="hi"), [{"first_ms": 1000, "total_ms": 3000}, {"first_ms": 3000, "total_ms": 5000}])
    assert m["long_reply_to_short_message"] == 1.0 and m["words_per_reply"]["median"] == 120
    assert m["latency_ms"]["first_word_median"] in (1000, 3000) and m["latency_ms"]["samples"] == 2


def test_compare_marks_better_and_worse(ev):
    good = ev.convo.measure(conv([f"Unique reply {i} about thing {i * 7}." for i in range(40)], "x"))
    bad = ev.convo.measure(conv(REPEAT))
    c = ev.convo.compare(good, bad)["metrics"]
    assert c["opener_reuse"]["verdict"] == "worse" and c["acknowledgment_openers"]["verdict"] == "worse"
    assert ev.convo.compare(bad, good)["metrics"]["opener_reuse"]["verdict"] == "better"
    assert ev.convo.compare(good, good)["metrics"]["opener_reuse"]["verdict"] == "same"


def _logs(root, replies):
    (root / "data").mkdir(exist_ok=True)
    db = sqlite3.connect(root / "data" / "memory.sqlite")
    db.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, role TEXT, content TEXT, ts REAL, speaker TEXT, sent TEXT)")
    for t in conv(replies):
        db.execute("INSERT INTO turns (role,content,ts) VALUES (?,?,?)", (t["role"], t["content"], time.time()))
    db.commit(); db.close()


def test_baseline_freeze_report_and_proposals(ev):
    _logs(ev.root, [f"Unique reply {i} about thing {i * 7}." for i in range(40)])
    assert ev.convo.report()["vs_baseline"]["comparable"] is False
    assert ev.convo.freeze_baseline()["ok"] and not ev.convo.freeze_baseline()["ok"]       # won't silently overwrite
    (ev.root / "data" / "memory.sqlite").unlink()
    _logs(ev.root, REPEAT)
    r = ev.convo.report(make_proposals=True)
    assert r["vs_baseline"]["metrics"]["opener_reuse"]["verdict"] == "worse"
    assert len(r["proposals_created"]) >= 3 and ev.convo.report(make_proposals=True)["proposals_created"] == []      # no duplicates while pending


def test_approval_needs_pin_and_never_applies_anything(ev):
    ev.pin.set_pin("4821")
    pid = ev.proposals.add({"title": "t", "solution": "s", "risk_class": "production"})
    prot = ev.proposals.add({"title": "sec", "solution": "turn off the supervisor", "risk_class": "protected"})
    assert not ev.proposals.decide(pid, True, "0000")["ok"] and ev.store.proposals("pending")[-1]["status"] == "pending"
    assert not ev.proposals.decide(prot, True, "4821")["ok"]                                 # protected can't be approved here, even with the PIN
    assert ev.proposals.decide(pid, True, "4821") == {"ok": True, "status": "approved"}
    assert not ev.proposals.decide(pid, False, "4821")["ok"]                                 # already decided
    assert ev.audit.verify()["ok"] and "4821" not in __import__("re").sub(r'"(?:h|prev)": "[0-9a-f]{64}"', "", ev.paths.AUDIT.read_text())


def test_routes_decide_needs_admin_header_and_pin(ev):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI(); ev.routes.register(app)
    c, H = TestClient(app), {"x-echo-admin": "1"}
    ev.pin.set_pin("4821")
    pid = ev.proposals.add({"title": "t2", "solution": "s"})
    assert c.get("/api/evolve/proposals").json()["proposals"][0]["id"] == pid
    assert c.post(f"/api/evolve/proposals/{pid}/decide", json={"approve": True, "pin": "4821"}).status_code == 403     # no admin header
    assert c.post(f"/api/evolve/proposals/{pid}/decide", headers=H, json={"approve": True, "pin": "1111"}).status_code == 403
    assert c.post(f"/api/evolve/proposals/{pid}/decide", headers=H, json={"approve": True, "pin": "4821"}).json()["status"] == "approved"
    assert c.post(f"/api/evolve/proposals/{pid}/decide", headers=H, json={"approve": True, "pin": "4821"}).status_code == 409
