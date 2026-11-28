"""Orion Stage 2: the precision ledger (core/feeling.py Ledger + its wiring). Deterministic: scripted turns, no model, no clock."""
import json
import random
import sqlite3

import pytest
from fastapi.testclient import TestClient

from core import feeling as fl
from core.config import PersonaConfig
from core.edim_link import EdimLink
from core.llm import EchoBackend
from core.server import create_app
from memory.entities import Entities
from memory.store import Memory, MemoryStore


def msg(kind, conf=0.9):
    return [{"type": kind, "conf": conf, "why": ["t"]}]


# 1 ------------------------------------------------------------------ steps and bounds
def test_steps_and_bounds():
    L = fl.Ledger()
    for _ in range(3):
        L.record("retrieval", False)
    assert L.weight("retrieval") == pytest.approx(0.35)
    for _ in range(3):
        L.record("retrieval", True)
    assert L.weight("retrieval") == pytest.approx(0.5)
    for _ in range(20):
        L.record("grounding", False)
    assert L.weight("grounding") == pytest.approx(fl.P_MIN)
    for _ in range(40):
        L.record("metacog", True)
    assert L.weight("metacog") == pytest.approx(fl.P_MAX)
    e = L.s["grounding"]
    assert e["n"] == 20 and e["wrong"] == 20 and e["right"] == 0


def test_unknown_source_is_ignored_and_default_weight():
    L = fl.Ledger()
    assert L.record("nonsense", True) is False and L.weight("nonsense") == fl.P_START


def test_a_source_that_did_not_contribute_is_untouched():
    f = fl.Feeling()
    f.observe(1, msg("question"), "t1")           # nothing was answered before: no memory, label, or check to score
    assert f.ledger.s["retrieval"]["n"] == 0 and f.ledger.s["grounding"]["n"] == 0 and f.ledger.s["metacog"]["n"] == 0
    assert f.ledger.s["edim_intents"]["n"] == 2   # but the prediction made for this message is scored (intent; topic + correction)


# 2 ------------------------------------------------------------------ the five scoring rules
def reply_then(f, turn, kinds, mem=True, label="known", hints=(), superseded=False):
    f.note_reply([1] if mem else [], label, list(hints))
    f.observe(turn, [{"type": k, "conf": 0.9} for k in kinds], "t1", superseded=superseded)
    return list(f.scored)


def test_correction_of_a_used_memory_drops_retrieval_and_grounding():
    f = fl.Feeling()
    f.observe(1, msg("question"), "t1")
    hit = reply_then(f, 2, ["correction"], label="known")
    assert "retrieval" in hit and "grounding" in hit
    assert f.ledger.weight("retrieval") == pytest.approx(0.45) and f.ledger.weight("grounding") == pytest.approx(0.45)


def test_unchallenged_known_answer_raises_retrieval_and_grounding():
    f = fl.Feeling()
    f.observe(1, msg("question"), "t1")
    reply_then(f, 2, ["information_sharing"], label="believed")
    assert f.ledger.weight("retrieval") == pytest.approx(0.55) and f.ledger.weight("grounding") == pytest.approx(0.55)


def test_a_hedge_that_was_corrected_counts_as_right_for_grounding():
    f = fl.Feeling()
    f.observe(1, msg("question"), "t1")
    reply_then(f, 2, ["correction"], label="inferred")
    assert f.ledger.weight("grounding") == pytest.approx(0.55)
    assert f.ledger.s["retrieval"]["n"] == 1 and f.ledger.weight("retrieval") == pytest.approx(0.45)   # the memory I used WAS corrected


def test_metacog_check_scored_by_the_next_message():
    f = fl.Feeling()
    f.observe(1, msg("question"), "t1")
    reply_then(f, 2, ["acknowledgement"], mem=False, label="none", hints=["date_check"])
    assert f.ledger.weight("metacog") == pytest.approx(0.55)
    reply_then(f, 3, ["correction"], mem=False, label="none", hints=["claim_done"])
    assert f.ledger.weight("metacog") == pytest.approx(0.5)
    reply_then(f, 4, ["correction"], mem=False, label="none", hints=["dialogue_note"])   # not a metacog check
    assert f.ledger.s["metacog"]["n"] == 2


def test_entities_confirmed_and_superseded():
    f = fl.Feeling()
    f.observe(1, msg("question"), "t1")
    reply_then(f, 2, ["confirmation"], label="known")
    assert f.ledger.weight("entities") == pytest.approx(0.55)
    f.observe(3, msg("correction"), "t1", superseded=True)
    assert f.ledger.weight("entities") == pytest.approx(0.5)


def test_edim_intents_scored_against_the_prediction():
    f = fl.Feeling()
    for i in range(40):
        f.observe(i + 1, msg("question" if i % 2 == 0 else "acknowledgement"), "t1")
    right = f.ledger.s["edim_intents"]["right"]
    f.observe(41, msg("question"), "t1")           # as the pattern says
    assert f.ledger.s["edim_intents"]["right"] > right
    wrong = f.ledger.s["edim_intents"]["wrong"]
    f.observe(42, msg("emotional_disclosure"), "t1")
    assert f.ledger.s["edim_intents"]["wrong"] > wrong


def test_fact_precision_drops_when_replaced_and_the_new_one_starts_at_half(tmp_path):
    store = MemoryStore(tmp_path / "m.sqlite")
    ents = Entities(store, {"self": "the owner", "echo": "Echo", "entities": [{"name": "the loved one", "type": "person", "aliases": []}]})
    m = store.save(Memory(content="the loved one is a teacher."))
    ents.apply(m, {"entities": [], "facts": [{"subject": "the loved one", "predicate": "is_a", "object": "teacher", "quote": "the loved one is a teacher"}]}, "t")
    before = store.db.execute("SELECT id, precision FROM facts").fetchall()
    assert len(before) == 1 and before[0][1] == 0.5
    store.correct(m.id, "the loved one is a nurse.")
    m2 = store.get(m.id)
    ents.apply(m2, {"entities": [], "facts": [{"subject": "the loved one", "predicate": "is_a", "object": "nurse", "quote": "the loved one is a nurse"}]}, "t")
    rows = {r[0]: (r[1], r[2]) for r in store.db.execute("SELECT id, precision, retired FROM facts")}
    old, new = rows[before[0][0]], [v for k, v in rows.items() if k != before[0][0]][0]
    assert old[0] == pytest.approx(0.45) and old[1] is not None      # replaced: lost precision, kept (never deleted)
    assert new[0] == 0.5 and new[1] is None                          # its replacement starts at 0.5


# 3 ------------------------------------------------------------------ hedging in the real reply path
def seeded_app(tmp_path, monkeypatch, retrieval_precision, mode="on"):
    sources = {k: {"precision": 0.5, "n": 0, "right": 0, "wrong": 0} for k in fl.SOURCES}
    n = 10
    sources["retrieval"] = {"precision": retrieval_precision, "n": n, "right": 0, "wrong": n}
    (tmp_path / "state.json").write_text(json.dumps({"version": 1, "precision": {"version": 1, "sources": sources}}))
    monkeypatch.setenv("ECHO_EDIM", "on")
    monkeypatch.setenv("ECHO_AWARENESS", "off")
    monkeypatch.setenv("ECHO_FEELING", mode)
    store = MemoryStore(tmp_path / "m.sqlite")
    store.save(Memory(content="The blue canoe is stored in the rafters of the old boat shed."))
    for i in range(60):   # newer and more than the pack holds, so retrieval (not the always-in-mind pack) has to find the canoe
        store.save(Memory(content=f"Filler memory number {i} about unrelated things like gadget{i} and widget{i}."))
    return TestClient(create_app(PersonaConfig(), EchoBackend(), store))


def ask(client, text):
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"text": text})
        while not ((m := ws.receive_json())["type"] == "state" and m["state"] == "idle"):
            pass


def hints(tmp_path):
    rows = sqlite3.connect(tmp_path / "workspace.sqlite").execute("SELECT record FROM turns ORDER BY id").fetchall()
    return [json.loads(r[0])["hints"] for r in rows]


def test_low_retrieval_precision_hedges_and_high_does_not(tmp_path, monkeypatch):
    c = seeded_app(tmp_path, monkeypatch, 0.2)
    ask(c, "blue canoe stored rafters boat shed")
    assert any("precision_hedge" in h for h in hints(tmp_path))


def test_hedge_only_in_on_mode(tmp_path, monkeypatch):
    c = seeded_app(tmp_path, monkeypatch, 0.2, mode="shadow")
    ask(c, "blue canoe stored rafters boat shed")
    assert not any("precision_hedge" in h for h in hints(tmp_path))


def test_high_precision_states_flatly(tmp_path, monkeypatch):
    c = seeded_app(tmp_path, monkeypatch, 0.8)
    ask(c, "blue canoe stored rafters boat shed")
    assert not any("precision_hedge" in h for h in hints(tmp_path))


# 4 ------------------------------------------------------------------ interrupt rule
def test_interrupt_threshold():
    assert fl.Ledger.interrupt_worthy(0.71) and not fl.Ledger.interrupt_worthy(0.7) and not fl.Ledger.interrupt_worthy(0.4)


# 5 ------------------------------------------------------------------ calibration (meta-d')
def calibration_curve(outcomes):
    """outcomes: (precision at the time, was it right). Accuracy per precision band, lowest band first."""
    bands = {}
    for p, ok in outcomes:
        bands.setdefault(round(p * 5) / 5, []).append(ok)
    return [sum(v) / len(v) for _k, v in sorted(bands.items()) if len(v) >= 5]


def test_stated_confidence_predicts_correctness_and_random_confidence_fails():
    rng = random.Random(7)
    truth = {"edim_intents": 0.9, "metacog": 0.75, "retrieval": 0.55, "entities": 0.3, "grounding": 0.1}
    L, seen = fl.Ledger(), []
    for _ in range(80):                                     # >= 50 scripted turns per source
        for src, acc in truth.items():
            ok = rng.random() < acc
            seen.append((L.weight(src), ok))                # the confidence stated BEFORE the outcome
            L.record(src, ok)
    curve = calibration_curve(seen)
    assert len(curve) >= 3 and all(b >= a - 0.05 for a, b in zip(curve, curve[1:])) and curve[-1] - curve[0] > 0.3
    order = sorted(truth, key=truth.get)
    assert [L.weight(s) for s in order] == sorted(L.weight(s) for s in order)      # trusted in order of how right they were
    shuffled = [(rng.random() * 0.8 + 0.1, ok) for _p, ok in seen]                  # random confidence
    bad = calibration_curve(shuffled)
    assert bad[-1] - bad[0] < 0.15                                                  # carries no information: the test catches it


# 6 ------------------------------------------------------------------ corrupt state never breaks anything
@pytest.mark.parametrize("junk", ["garbage", {"version": 2}, {"version": 1, "sources": {"retrieval": {"precision": 7, "n": 1, "right": 1, "wrong": 0}}},
                                  {"version": 1, "sources": {"retrieval": {"precision": 0.5, "n": 3, "right": 1, "wrong": 1}}}, 42, [1, 2]])
def test_corrupt_section_is_all_half(junk):
    L = fl.Ledger(junk)
    assert all(L.weight(k) == fl.P_START and L.s[k]["n"] == 0 for k in fl.SOURCES) and L.degraded


def test_corrupt_state_file_never_breaks_a_turn(tmp_path, monkeypatch):
    (tmp_path / "state.json").write_text(json.dumps({"version": 1, "precision": "garbage", "feeling": "junk"}))
    monkeypatch.setenv("ECHO_EDIM", "on")
    monkeypatch.setenv("ECHO_FEELING", "on")
    c = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    ask(c, "Hello there.")
    ask(c, "How are you?")
    assert c.get("/api/feeling").json()["errors"] == 0 and len(hints(tmp_path)) == 2


def test_snapshot_roundtrip_and_persistence(tmp_path, monkeypatch):
    L = fl.Ledger()
    for _ in range(4):
        L.record("entities", False)
    L2 = fl.Ledger(json.loads(json.dumps(L.snapshot())))
    assert L2.snapshot() == L.snapshot() and not L2.degraded

    class St:
        data = {}

        def set(self, k, v):
            self.data[k] = v
    st = St()
    a = EdimLink(st, edim="on", awareness="off", feeling="on")
    for t in ["What is the weather?", "Thanks.", "Is it raining?"]:
        a.user(t, None)
        a.record()
    assert st.data["precision"]["version"] == 1 and st.data["precision"]["sources"]["edim_intents"]["n"] > 0
    b = EdimLink(st, edim="on", awareness="off", feeling="on")
    assert b.fe.ledger.snapshot() == a.fe.ledger.snapshot()


def test_weight_hit_uses_z():
    L = fl.Ledger()
    hi, lo = type("H", (), {"z": 4.0})(), type("H", (), {"z": 0.0})()
    assert L.weight_hit(hi) == pytest.approx(0.5) and L.weight_hit(lo) == pytest.approx(0.25)
    assert L.weight_z("retrieval", None) == pytest.approx(0.375)   # no z: middle


def test_retrieval_is_unchanged_unless_on(tmp_path, monkeypatch):
    c = seeded_app(tmp_path, monkeypatch, 0.8, mode="shadow")
    ask(c, "blue canoe stored rafters boat shed")
    assert c.get("/api/feeling").json()["feeling"] == "shadow"


def test_ledger_survives_a_restart_through_the_real_state_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_EDIM", "on")
    monkeypatch.setenv("ECHO_AWARENESS", "off")
    monkeypatch.setenv("ECHO_FEELING", "on")
    mk = lambda: TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))  # noqa: E731
    c = mk()
    for t in ["What is the weather?", "Thanks.", "Is it raining?", "Okay."]:
        ask(c, t)
    first = c.get("/api/feeling").json()
    assert first["turns_learned"] == 4 and first["precision"]["sources"]["edim_intents"]["n"] == 8
    again = mk().get("/api/feeling").json()                                  # a fresh app on the same state file
    assert again["turns_learned"] == 4 and again["precision"] == first["precision"]
