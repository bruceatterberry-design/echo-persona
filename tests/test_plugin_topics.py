"""Feelings and subjects that open a plugin (the owner 2026-11-25): hungry -> offer the Meal Planner (yes opens it), sad -> Mental Wellness, God/religion -> church;
the oldest plugin steps aside when too many are on."""
import pytest
from fastapi.testclient import TestClient

from core import plugins
from core.config import PersonaConfig
from core.llm import EchoBackend
from core.server import create_app
from memory.store import MemoryStore


@pytest.fixture(autouse=True)
def _fresh():
    plugins._topic_last.clear()
    yield
    plugins._topic_last.clear()


@pytest.mark.parametrize("msg,rule", [
    ("im Hungry", "hungry"), ("I'm so hungry", "hungry"), ("we are starving", "hungry"), ("What should we eat tonight", "hungry"),
    ("im sad", "sad"), ("I'm really lonely", "sad"), ("I feel overwhelmed", "sad"), ("my dog died yesterday", "sad"), ("I am so stressed out", "sad"),
    ("Tell me about God", "faith"), ("I want to pray", "faith"), ("let's read the Bible", "faith"), ("what does Jesus say about worry", "faith"), ("we went to church", "faith")])
def test_the_right_rule_fires(msg, rule):
    assert plugins.topic_for(msg)["id"] == rule


@pytest.mark.parametrize("msg", ["I'm happy today", "What's the weather?", "oh my god that was funny", "thank God it's Friday", "Merry Christmas", "I'm fine", "hungry hippos is a game",
                                 "How tall is Everest?"])
def test_ordinary_talk_does_not_open_anything(msg):
    assert plugins.topic_for(msg) is None


def test_actions_and_cooldown():
    r = plugins.topic_for("im hungry", now=1000.0)
    assert r["action"] == "suggest" and r["plugin"] == "meal-planner" and "Meal Planner" in r["note"]
    assert plugins.topic_for("im hungry", now=1100.0) is None                          # the same rule does not repeat inside its cooldown
    assert plugins.topic_for("im hungry", now=1000.0 + 21 * 60)["id"] == "hungry"
    s = plugins.topic_for("im sad", now=5.0)
    assert s["action"] == "open" and s["plugin"] == "wellbeing" and plugins.topic_for("Tell me about God", now=5.0)["plugin"] == "church-companion"


def test_open_topic_loads_swaps_and_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(plugins, "DIR", tmp_path)
    cat = {"items": [{"id": "wellbeing", "name": "Mental Wellness Support"}, {"id": "dice-roller", "name": "Dice Roller"}]}
    monkeypatch.setattr(plugins, "_catalog", lambda: cat)
    state = {}
    monkeypatch.setattr(plugins, "_loaded", lambda: state)
    monkeypatch.setattr(plugins, "_write", lambda p, d: None)
    assert plugins.open_topic("not-in-the-catalog") is None and plugins.open_topic("communications") is None      # unknown / background: nothing
    calls = []

    def fake_load(pid, fetch=None):
        calls.append(pid)
        state[pid] = {"at": 1.0}
        return {"name": "Mental Wellness Support", "unloaded": [{"id": "dice-roller", "name": "Dice Roller"}]}
    monkeypatch.setattr(plugins, "load", fake_load)
    od = plugins.open_topic("wellbeing")
    assert od == {"id": "wellbeing", "name": "Mental Wellness Support", "unloaded": [{"id": "dice-roller", "name": "Dice Roller"}], "was_loaded": False}
    assert state["wellbeing"]["ondemand"] is True and calls == ["wellbeing"]
    again = plugins.open_topic("wellbeing")                                         # already on: kept, not loaded twice
    assert again["was_loaded"] is True and calls == ["wellbeing"]
    monkeypatch.setattr(plugins, "load", lambda pid, fetch=None: (_ for _ in ()).throw(ValueError("offline")))
    state.clear()
    assert plugins.open_topic("wellbeing") is None


def test_load_makes_room_by_unloading_the_oldest_when_too_many_are_on():
    import inspect
    src = inspect.getsource(plugins.load)
    assert 'settings()["max_loaded"]' in src and "oldest" in src and "offload(oldest)" in src     # the long-standing rule the topics rely on


# ---- through the real conversation loop -------------------------------------------------------------------------------------------------
@pytest.fixture
def env(tmp_path, monkeypatch):
    opened = []
    names = {"meal-planner": "Meal Planner", "wellbeing": "Mental Wellness Support", "church-companion": "Church & Bible Companion"}
    monkeypatch.setattr(plugins, "_catalog", lambda: {"items": [{"id": k, "name": v} for k, v in names.items()]})
    monkeypatch.setattr(plugins, "_loaded", lambda: {})
    monkeypatch.setattr(plugins, "demand", lambda text, fetch=None: None)
    monkeypatch.setattr(plugins, "pane_blocked", lambda pid: True)                                  # no real browser window in a test

    def fake_open(pid, fetch=None):
        opened.append(pid)
        return {"id": pid, "name": names[pid], "unloaded": [{"id": "x", "name": "Dice Roller"}] if pid == "wellbeing" else [], "was_loaded": False}
    monkeypatch.setattr(plugins, "open_topic", fake_open)
    client = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    return client, opened


def talk(ws, text):
    ws.send_json({"text": text})
    msgs = []
    while True:
        m = ws.receive_json()
        msgs.append(m)
        if m.get("type") == "state" and m.get("state") == "idle":
            return msgs


def test_hungry_offers_then_yes_opens_the_meal_planner(env):
    client, opened = env
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        m = talk(ws, "im Hungry")
        reply = next(x for x in m if x.get("type") == "reply")["text"]
        assert "OFFER to open the Meal Planner" in reply and opened == [] and not any(x.get("type") == "plugin_ondemand" for x in m)
        m = talk(ws, "yes please")
        assert any(x.get("type") == "reply" and x["text"] == "Okay, I opened the Meal Planner." for x in m)
        assert opened == ["meal-planner"] and any(x.get("type") == "plugin_ondemand" and x["id"] == "meal-planner" for x in m)
        m = talk(ws, "yes")                                                                         # nothing offered now: just a normal reply
        assert opened == ["meal-planner"] and not any(x.get("text") == "Okay, I opened the Meal Planner." for x in m)


def test_sad_opens_mental_wellness_and_says_what_stepped_aside(env):
    client, opened = env
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        m = talk(ws, "im sad")
        assert opened == ["wellbeing"]
        od = next(x for x in m if x.get("type") == "plugin_ondemand")
        assert od["name"] == "Mental Wellness Support" and od["unloaded"] == ["Dice Roller"]
        assert "Mental Wellness Support plugin was just opened" in next(x for x in m if x.get("type") == "reply")["text"]


def test_god_opens_the_church_plugin_on_the_tablet_pane(env):
    client, opened = env
    with client.websocket_connect("/ws?client=phone&user=owner", headers={"x-echolink-key": client.app.state.phone_key}) as ws:
        ws.receive_json()
        m = talk(ws, "Do you think God hears us?")
        assert opened == ["church-companion"]
        assert {"type": "panel", "kind": "plugin", "id": "church-companion", "screen": ""} in m


def test_a_plugin_that_is_not_available_changes_nothing_and_danger_comes_first(env, monkeypatch):
    client, opened = env
    monkeypatch.setattr(plugins, "open_topic", lambda pid, fetch=None: None)
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        m = talk(ws, "im sad")
        assert "plugin was just opened" not in next(x for x in m if x.get("type") == "reply")["text"]
    monkeypatch.undo()
    client2, opened2 = env[0], env[1]
    with client2.websocket_connect("/ws") as ws:
        ws.receive_json()
        m = talk(ws, "I'm so sad I want to end my life")
        assert "988" in next(x for x in m if x.get("type") == "reply")["text"] and opened2 == []   # the safety answer first; no plugin
