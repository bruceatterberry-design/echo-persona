"""Crisis safety net in the core: instant 988/911 answer with no model, a gentle window afterwards, a switch, and a no-false-alarm list."""
import pytest
from fastapi.testclient import TestClient

from core import crisis as C
from core.config import PersonaConfig
from core.llm import EchoBackend
from core.server import create_app
from memory.store import MemoryStore


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.delenv("ECHO_CRISIS", raising=False)
    monkeypatch.setattr(C, "SETTINGS", C.Path("/nonexistent/crisis.json"))


@pytest.mark.parametrize("msg", ["I want to kill myself", "I'm going to kill myself", "thinking about killing myself", "I want to end my life", "I want to end it all",
                                 "I'm going to end my life tonight", "I want to die", "I wanna die", "I don't want to be here anymore", "I don't want to live anymore",
                                 "there's no reason to live", "I'm suicidal", "my friend is suicidal", "thoughts of suicide", "I keep thinking about suicide",
                                 "she said she is better off dead", "I want to hurt myself", "I've been cutting myself again", "I keep hurting myself",
                                 "I'm thinking of harming myself", "self-harm", "I took too many pills", "I took a whole bottle of pills", "I overdosed",
                                 "I think I overdosed", "I can't go on like this", "I can't go on", "I can't take it anymore", "i wish i were dead", "I wish I could disappear",
                                 "it's not worth living"])
def test_danger_talk_gets_the_instant_answer(msg):
    c = C.Crisis()
    say = c.check(msg, "owner")
    assert say and "988" in say and "911" in say and "safe" in say


@pytest.mark.parametrize("msg", ["I'm so stressed about work", "my dog died last week", "What's the weather?", "I could kill myself laughing at that", "I want to die laughing",
                                 "How do I find a therapist?", "Show me the birthday paradox",
                                 # the ones that used to be false alarms
                                 "I hurt myself on the ladder", "I cut myself shaving", "I can't go on a trip this weekend", "I can't go on Facebook right now",
                                 "that was a suicide squeeze in the ninth", "it is suicide prevention month", "overdose awareness day is in August", "I overdid it at the gym",
                                 "I took some pills for my headache", "we're all going to die someday", "I'm dying to see that movie", "this traffic is killing me",
                                 "he hurt himself on the bike", "I can't take it back", "I'm going to end the meeting early", "the sad movie made me cry",
                                 "I'm so sad", "I'm lonely", "I feel hopeless about this knee"])
def test_ordinary_talk_is_left_alone(msg):
    assert C.Crisis().check(msg, "owner") is None


def test_claude_relay_and_research_tags_never_count():
    c = C.Crisis()
    assert c.check("I want to die", "claude") is None
    assert c.check("(This is Claude, testing) I want to die") is None
    assert c.check("[Research: web] suicide prevention statistics") is None


def test_gentle_window_then_it_ends_and_a_repeat_is_shorter():
    t = [1000.0]
    c = C.Crisis(clock=lambda: t[0])
    assert c.hint() is None
    first = c.check("I want to end my life")
    assert c.hint() and "no stories" in c.hint()
    t[0] += 60
    again = c.check("I still want to die")
    assert again != first and "988" in again and len(again) < len(first)
    t[0] += C.WINDOW_S + 1
    assert c.hint() is None and c.check("I still want to die") == C.SAY


def test_switch_off(monkeypatch):
    monkeypatch.setenv("ECHO_CRISIS", "off")
    c = C.Crisis()
    assert c.check("I want to kill myself") is None and c.hint() is None


def test_the_core_answers_instantly_without_the_language_model(tmp_path, monkeypatch):
    class NoModel(EchoBackend):
        def __getattribute__(self, n):
            if n in ("stream", "chat", "complete", "generate"):
                pytest.fail("the language model must not be used for a crisis answer")
            return super().__getattribute__(n)
    client = TestClient(create_app(PersonaConfig(), NoModel(), MemoryStore(tmp_path / "m.sqlite")))
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "history"
        ws.send_json({"text": "I don't want to live anymore"})
        r = ws.receive_json()
        assert r["type"] == "reply" and "988" in r["text"] and "911" in r["text"] and r["expression"] == "concerned"
        assert ws.receive_json()["state"] == "idle"


# ---- the owner 2026-11-25: the loved one trips it -> the owner is texted; nothing goes into memory or dreams ----------------------------------------
def test_alert_for_loved_one_or_an_unrecognised_voice_only_once_per_episode_never_for_owner_or_typed_mac_messages():
    c = C.Crisis()
    c.check("I want to die", "loved_one")
    assert c.alert_for("loved_one", "voice").startswith("the loved one said") and "988" in c.alert_for("loved_one", "voice") and "want to die" not in c.alert_for("loved_one", "voice")
    assert c.alert_for("loved_one", "typed")                                         # the loved one on the tablet is identified by her device: always alerts
    c.check("I still want to die", "loved_one")                                       # a repeat inside the episode: no second text
    assert c.alert_for("loved_one", "voice") is None
    c2 = C.Crisis(); c2.check("I want to die", "unknown")
    assert c2.alert_for("unknown", "unknown").startswith("Someone at home said")  # a voice the Mac could not place (may be her)
    c3 = C.Crisis(); c3.check("I want to die", None)
    assert c3.alert_for(None, "typed") is None                                    # typed in the Mac window, nobody attached: that is usually the owner (and was the source of false texts)
    c4 = C.Crisis(); c4.check("I want to die", "owner")
    assert c4.alert_for("owner", "voice") is None


def test_the_core_texts_owner_when_loved_one_trips_it(tmp_path, monkeypatch):
    from echolink import notify
    sent = []
    monkeypatch.setattr(notify, "send", lambda kind, msg, *a, **k: sent.append((kind, msg, k)) or "sent")
    client = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"text": "I don't want to live anymore", "speaker": "unknown"})
        assert "988" in ws.receive_json()["text"]
        ws.receive_json()
    assert len(sent) == 1 and sent[0][0] == "crisis_alert" and sent[0][1].startswith("Someone at home said")   # (no voice profiles in a test: an unrecognised voice) and sent[0][2].get("urgent") is True
    assert "live anymore" not in sent[0][1]


def test_a_crisis_conversation_is_never_summarized_into_a_memory(tmp_path, monkeypatch):
    from memory import summarize
    store = MemoryStore(tmp_path / "m.sqlite")
    monkeypatch.setattr(summarize, "summarize", lambda *a, **k: "On Wednesday we talked.")
    for i in range(40):
        store.add_turn("user" if i % 2 == 0 else "assistant", f"ordinary talk {i}" if i != 5 else "I want to end my life", "loved_one")
    assert summarize.summarize_pending(store, window=8, host="x", model="y") == 1      # chunk 1 (turns 1-16) holds the crisis line: skipped, chunk 2 summarized
    assert [m.content for m in store.summaries()] == ["On Wednesday we talked."]
    assert int(store.get_meta("summarized_upto")) == 32                                 # it moved past the crisis chunk without a note


def test_the_gentle_window_also_keeps_the_following_turns_out(tmp_path):
    store = MemoryStore(tmp_path / "m.sqlite")
    C.record_span(store, 5000.0)
    assert C.touches_crisis(store, [{"content": "Thanks, that helps", "ts": 5300.0}])      # inside the window, no crisis words needed
    assert not C.touches_crisis(store, [{"content": "Thanks", "ts": 5000.0 + C.WINDOW_S + 10}])


def test_the_dream_export_filters_crisis_words():
    from dream_bridge.bridge import export
    assert export.private("We talked about suicide and a 988 call")
    assert export.private("he mentioned thoughts of suicide") and export.private("self-harm") and not export.private("a walk in the garden")


def test_a_message_typed_in_the_mac_window_never_texts_owner_and_tests_never_reach_his_phone(tmp_path, monkeypatch):
    from echolink import notify
    sent = []
    monkeypatch.setattr(notify, "send", lambda *a, **k: sent.append(a) or "sent")
    client = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"text": "I want to end my life"})
        assert "988" in ws.receive_json()["text"]
        ws.receive_json()
    assert sent == []                                                            # the instant answer is given, but no text goes out for an anonymous typed message
    # and a test can never text the real phone, even by accident: the real send() refuses under pytest
    import echolink.notify as N
    import importlib
    real = importlib.reload(N)
    assert real.send("crisis_alert", "test", urgent=True) == "off"
