"""Phase 6, live path: an approved dream insight reaches the model's prompt as ONE labelled note, an unapproved one never does, and the note is not kept in the conversation."""
import pytest
from fastapi.testclient import TestClient

from core.config import PersonaConfig
from core.llm import EchoBackend
from core.server import create_app
from memory import insights
from memory.store import Memory, MemoryStore
from voice.stt import FakeSTT

GOOD = "Fishing trips and the old boat both come up whenever the family talks about summers on the water."
Q = "Tell me about fishing at Lake Cumberland"


def build(tmp_path, approve, monkeypatch):
    # a real memory has hundreds of notes, so these two are NOT carried in the always-on instructions (which retrieval skips); an empty pack reproduces that
    monkeypatch.setattr("memory.context.chosen", lambda store, budget=0: [])
    s = MemoryStore(tmp_path / "m.sqlite")
    lake = s.save(Memory(content="the owner went fishing at Lake Cumberland with his father every summer."))
    boat = s.save(Memory(content="The old aluminum boat had a dented bow and a loud outboard motor."))
    i = insights.propose(s.db, GOOD, [lake.id, boat.id], "p1")["id"]
    assert insights.evaluate(s.db, i)["state"] == "evaluated"
    if approve:
        insights.approve(s.db, i, "owner")
    sent = []

    class Spy(EchoBackend):
        async def chat_stream(self, messages, model=None):
            sent.append(messages)
            async for x in super().chat_stream(messages):
                yield x
    return s, TestClient(create_app(PersonaConfig(), Spy(), s, FakeSTT())), sent


def say(c, text):
    with c.websocket_connect("/ws") as ws:
        ws.receive_json(); ws.send_json({"text": text})
        while ws.receive_json()["type"] != "reply":
            pass


@pytest.mark.parametrize("env,approve,expect", [("1", True, True), ("1", False, False), ("0", True, False)])
def test_note_reaches_the_prompt_only_when_approved_and_switched_on(tmp_path, monkeypatch, env, approve, expect):
    monkeypatch.setenv("ECHO_INSIGHTS", env)
    s, c, sent = build(tmp_path, approve, monkeypatch)
    say(c, Q)
    last = sent[-1][-1]["content"]
    assert ("worked out while reflecting" in last) is expect
    if expect:
        assert last.count("worked out while reflecting") == 1 and GOOD.rstrip(".") in last and "not something anyone told me" in last
        assert last.rstrip().endswith(Q)                                       # the note sits before the question, as other notes do


def test_note_is_never_saved_as_something_said_or_as_a_memory(tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_INSIGHTS", "1")
    s, c, sent = build(tmp_path, True, monkeypatch)
    before = s.db.execute("SELECT count(*) FROM memories").fetchone()[0]
    say(c, Q)
    say(c, "And what else do you remember?")
    # like every memory note, it rides with the turn it was sent on (turns are replayed "as sent" so the start of the prompt stays stable) and is not repeated on later turns
    assert sum(m["content"].count("worked out while reflecting") for m in sent[-1] if m["role"] == "user") == 1   # (the stand-in model echoes its prompt, so assistant turns are not counted)
    assert all("worked out while reflecting" not in r[0] for r in s.db.execute("SELECT content FROM turns WHERE role='user'"))
    assert s.db.execute("SELECT count(*) FROM memories").fetchone()[0] == before
    assert s.db.execute("SELECT uses FROM insights").fetchone()[0] >= 1          # use is recorded so it can fade when unused
