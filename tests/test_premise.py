"""A wrong simple arithmetic premise gets one note; right claims and everything it cannot parse are left alone."""
from core import premise


def test_wrong_premises_are_named():
    assert premise.wrong_claims("Since 7 times 8 is 54, what is 7 times 9?") == ["7 times 8 is 56, not 54"]
    assert premise.wrong_claims("Since 12 squared is 124, what is 13 squared?") == ["12 squared is 144, not 124"]
    assert premise.wrong_claims("15 plus 27 equals 43, right?") == ["15 plus 27 is 42, not 43"]
    assert premise.wrong_claims("90 minus 35 is 56") == ["90 minus 35 is 55, not 56"]
    assert premise.wrong_claims("84 divided by 4 is 22") == ["84 divided by 4 is 21, not 22"]
    assert premise.wrong_claims("2.5 x 4 is 11") == ["2.5 times 4 is 10, not 11"]


def test_right_or_unparseable_claims_stay_silent():
    for t in ("Since 7 times 8 is 56, what is 7 times 9?", "12 squared is 144", "What is 7 times 9?", "I bought 7 apples and 8 pears, which is 15 fruit",
              "Call me at 555 times are tough", "10 divided by 0 is 5", "The 3 of us pay 2 each"):
        assert premise.wrong_claims(t) == [], t
        assert premise.note(t) is None, t


def test_note_tells_the_reply_what_to_do():
    n = premise.note("Since 7 times 8 is 54, what is 7 times 9?")
    assert "7 times 8 is 56, not 54" in n and "first sentence" in n and n.startswith("[") and n.endswith("]")


def test_note_reaches_the_prompt_through_the_real_app(tmp_path, monkeypatch):
    """Through the real reply pipeline: the premise note is added once, the trace says so, and a correct premise gets nothing."""
    monkeypatch.setenv("ECHO_PREMISE", "1")
    from fastapi.testclient import TestClient
    from core.config import PersonaConfig
    from core.llm import EchoBackend
    from core.server import create_app
    from memory.store import MemoryStore
    from voice.stt import FakeSTT
    sent = []

    class Spy(EchoBackend):
        async def chat_stream(self, messages, model=None):
            sent.append(messages)
            async for x in super().chat_stream(messages):
                yield x
    c = TestClient(create_app(PersonaConfig(), Spy(), MemoryStore(tmp_path / "m.sqlite"), FakeSTT()))

    def say(t):
        with c.websocket_connect("/ws") as ws:
            ws.receive_json(); ws.send_json({"text": t})
            while ws.receive_json()["type"] != "reply":
                pass
    say("Since 7 times 8 is 54, what is 7 times 9?")
    say("Since 7 times 8 is 56, what is 7 times 9?")
    assert "7 times 8 is 56, not 54" in sent[0][-1]["content"] and sent[0][-1]["content"].count("Arithmetic check") == 1
    assert "Arithmetic check" not in sent[1][-1]["content"]
