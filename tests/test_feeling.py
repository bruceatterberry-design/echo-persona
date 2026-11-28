"""Feeling, Stage 1: prediction before each turn, error when it arrives. Deterministic, no model, no clock."""
import json
import sqlite3
import time
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from core import feeling as fl
from core.config import PersonaConfig
from core.edim_link import EdimLink
from core.llm import EchoBackend
from core.server import create_app
from memory import grounding
from memory.store import MemoryStore


def msg(kind, conf=0.9):
    return [{"type": kind, "conf": conf, "why": ["t"]}]


def test_error_falls_as_a_pattern_repeats():
    f, errs = fl.Feeling(), []
    for i in range(60):
        f.observe(i + 1, msg("question" if i % 2 == 0 else "acknowledgement"), "t1")
        errs.append(f.last.error)
    assert errs[0] > 0.9 and errs[-1] < 0.45 and errs[-1] < errs[30] < errs[10] < errs[0]


def test_surprise_is_a_large_error_and_bounded():
    f = fl.Feeling()
    for i in range(60):
        f.observe(i + 1, msg("question" if i % 2 == 0 else "acknowledgement"), "t1")
    f.observe(61, msg("question"), "t1")          # as expected
    f.observe(62, msg("emotional_disclosure"), "t1")   # after a question the pattern says acknowledgement
    assert f.last.error > 0.9
    for r in f.records:
        for k in ("error", "error_topic", "error_correction"):
            assert 0.0 < r[k] < 1.0               # smoothing: never exactly 0 or 1


def test_topic_and_correction_errors():
    f = fl.Feeling()
    for i in range(30):
        f.observe(i + 1, msg("information_sharing"), "t1")      # always the same topic, never a correction
    f.observe(31, msg("correction"), "t2")
    r = f.last
    assert r.error_topic > 0.9 and r.error_correction > 0.9


def test_confidence_says_how_little_it_knows():
    f = fl.Feeling()
    f.observe(1, msg("question"), "t1")
    assert f.last.confidence == 0.0
    for i in range(40):
        f.observe(i + 2, msg("question"), "t1")
    assert f.last.confidence > 0.9


def test_dominant_and_unknown_intents():
    assert fl.dominant([]) == "none" and fl.dominant([{"type": "weird", "conf": 1}]) == "none"
    assert fl.dominant([{"type": "question", "conf": 0.9}, {"type": "follow_up", "conf": 0.6}]) == "question"


def test_roundtrip_predicts_the_same():
    f = fl.Feeling()
    for i in range(25):
        f.observe(i + 1, msg("question" if i % 3 else "request"), f"t{i % 2}")
    g = fl.Feeling(json.loads(json.dumps(f.to_dict())))
    assert f.pred.predict(f.prev).top() == g.pred.predict(g.prev).top() and g.prev == f.prev


def test_ring_is_bounded_and_records_hold_no_words():
    f = fl.Feeling()
    for i in range(200):
        f.observe(i + 1, msg("question"), "t1")
    assert len(f.records) == fl.RING and len(f.to_dict()["records"]) <= fl.SAVE_MAX_ROWS
    allowed = set(fl.INTENTS) | {fl.START, fl.RULE}
    for r in f.records:
        for k, v in r.items():
            if isinstance(v, str):
                assert v in allowed, (k, v)
        assert set(r["predicted"]) <= set(fl.INTENTS)


def test_speed():
    f = fl.Feeling()
    t = time.perf_counter()
    for i in range(1000):
        f.observe(i + 1, msg("question"), "t1")
    assert (time.perf_counter() - t) / 1000 < 0.001


def test_retrieval_gap_is_kept_and_labels_unchanged():
    def hit(mid, why):
        return NS(memory=NS(id=mid, status="confirmed", confidence=0.9), why=why, score=1.0)
    g = grounding.label(NS(hits=[hit(1, ["meaning 0.71", "words a,b"])], facts={}))
    assert g.label == "known" and abs(g.gap - 0.29) < 1e-9
    assert g.as_record() == {"label": "known", "basis": ["meaning", "words"], "top_id": 1}   # record shape untouched
    assert grounding.label(NS(hits=[hit(1, ["fact"])], facts={}), "memory").gap is None       # no similarity, no gap
    f = fl.Feeling()
    f.observe(1, msg("question"), "t1")
    f.set_retrieval_gap(g.gap)
    assert f.last.retrieval_gap == pytest.approx(0.29) and f.records[-1]["retrieval_gap"] == 0.29
    f.set_retrieval_gap(None)
    assert f.last.retrieval_gap == pytest.approx(0.29)


class FakeState:
    def __init__(self):
        self.data = {}

    def set(self, k, v):
        self.data[k] = v


def test_switch_off_and_requires_edim():
    off = EdimLink(FakeState(), edim="on", awareness="off", feeling="off")
    off.user("Hello there.", None)
    assert off.fe is None and "feeling" not in off.record()
    no_edim = EdimLink(FakeState(), edim="off", awareness="off", feeling="on")
    assert no_edim.fe is None                      # it learns from EDIM's intents


def test_on_records_and_survives_restart():
    st = FakeState()
    a = EdimLink(st, edim="on", awareness="off", feeling="shadow")
    for t in ["What is the weather?", "Thanks.", "Is it going to rain tomorrow?", "Okay."]:
        a.user(t, None)
        out = a.record()
    assert out["feeling"]["rule"] == fl.RULE and st.data["feeling"]["predictor"]["n"] == 4
    b = EdimLink(st, edim="on", awareness="off", feeling="shadow")      # restart
    assert b.fe.pred.n == 4 and b.fe.prev == a.fe.prev


def test_failure_never_breaks_a_turn():
    st = FakeState()
    a = EdimLink(st, edim="on", awareness="off", feeling="on")

    def boom(*_a, **_k):
        raise RuntimeError("x")
    a.fe.observe = boom
    a.user("My computer is overheating.", None)
    assert a.last.get("up") is not None            # EDIM's result is intact
    assert a.errors == 1 and "feeling" not in a.last
    a.record()                                      # and recording still works


def records(tmp_path):
    rows = sqlite3.connect(tmp_path / "workspace.sqlite").execute("SELECT record FROM turns ORDER BY id").fetchall()
    return [json.loads(r[0]) for r in rows]


def test_through_the_real_reply_path(tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_EDIM", "on")
    monkeypatch.setenv("ECHO_AWARENESS", "off")
    monkeypatch.setenv("ECHO_FEELING", "on")
    c = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    for t in ["My computer is overheating badly.", "By the way, what time is it?", "It happens mostly when gaming."]:
        with c.websocket_connect("/ws") as ws:
            ws.receive_json()
            ws.send_json({"text": t})
            while not ((m := ws.receive_json())["type"] == "state" and m["state"] == "idle"):
                pass
    recs = records(tmp_path)
    assert all("feeling" in r["dialogue"] for r in recs) and recs[-1]["dialogue"]["feeling"]["turn"] == 3
    api = c.get("/api/feeling").json()
    assert api["feeling"] == "on" and api["turns_learned"] == 3 and api["errors"] == 0
    assert json.loads((tmp_path / "state.json").read_text())["feeling"]["predictor"]["n"] == 3


def test_default_is_off(tmp_path, monkeypatch):
    from core import edim_link
    monkeypatch.setenv("ECHO_EDIM", "on")
    monkeypatch.delenv("ECHO_FEELING", raising=False)
    monkeypatch.setattr(edim_link, "SETTINGS", tmp_path / "no-such-config.json")   # nothing configured: off (the live config may say shadow)
    c = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    assert c.get("/api/feeling").json()["feeling"] == "off"
