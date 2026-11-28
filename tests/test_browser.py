import json

import pytest
from fastapi.testclient import TestClient

from core import browser
from core.config import ROOT, PersonaConfig
from core.llm import EchoBackend
from core.server import create_app
from memory.store import MemoryStore

SHORTCUTS = browser.load_shortcuts(ROOT / "config" / "browser.json")


def opens(text):
    a = browser.parse(text, SHORTCUTS)
    return a and (a.url if a.url is not None else a.script)


@pytest.mark.parametrize("text,expect", [
    ("Open the loved one's YouTube", "authuser=loved-one@example.com"),
    ("hey echo, can you open up the owner's YouTube please", "authuser=owner@example.com"),
    ("Pull up your YouTube.", "authuser=owner@example.com"),
    ("open the weather channel", "https://weather.com/"),
    ("Open Chrome and go to the Weather Channel", "https://weather.com/"),
    ("show me the weather", "https://weather.com/"),
    ("open the voice studio", "scripts/open_studio.sh"),
    ("Could you open the loved one's Google Drive folder?", "authuser=loved-one@example.com"),
    ("go to weather dot com slash maps", "https://weather.com/maps"),
    ("open a chrome window to kansas dot gov", "https://kansas.gov"),
    ("Open Chrome to https://www.example.org/page?x=1", "https://www.example.org/page?x=1"),
    ("echo, go to apple.com.", "https://apple.com"),
    ("Hey echo, open Laura's YouTube.", "authuser=loved-one@example.com"),
    ("Ecco, open Laurie's Google Drive", "authuser=loved-one@example.com"),
])
def test_opens(text, expect):
    assert expect in (opens(text) or "")


@pytest.mark.parametrize("text", [
    "open up about your day", "show me how you make pancakes", "start a story about the lake",
    "what's the weather like", "I opened the door", "open your heart",
])
def test_conversation_is_left_alone(text):
    assert browser.parse(text, SHORTCUTS) is None


def test_unsure_asks_instead_of_guessing():
    for text in ("open chrome to the place with the cats", "go to the cat place"):
        a = browser.parse(text, SHORTCUTS)
        assert a.url is None and a.script is None and "address" in a.say


def test_plain_youtube_asks_whose_then_follows_up():
    a = browser.parse("open YouTube", SHORTCUTS)
    assert a.url is None and "the loved one" in a.say and a.answers
    assert "lorid" in browser.answer("the loved one's", a.answers, SHORTCUTS).url
    assert "batts3786" in browser.answer("yours.", a.answers, SHORTCUTS).url
    assert browser.answer("what time is it", a.answers, SHORTCUTS) is None


def test_only_web_addresses():
    assert browser.spoken_url("file:///etc/passwd") is None
    assert browser.spoken_url("javascript:alert(1)") is None
    assert browser.spoken_url("hello there") is None


def test_loved_one_folder_uses_ai_documents_when_known(tmp_path):
    assert "my-drive" in browser.loved_one_ai_documents(tmp_path)
    (tmp_path / "loved-one@example.com.json").write_text(json.dumps({"folder_id": "abc_123-X"}))
    assert "/folders/abc_123-X?authuser=" in browser.loved_one_ai_documents(tmp_path)


def test_scripts_stay_inside_echo():
    assert browser.run(browser.Action(say="", script="../../../../bin/ls")) is False


def test_chat_opens_without_the_llm(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(browser, "run", lambda a: opened.append(a.url) or True)
    client = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "history"
        ws.send_json({"text": "Hey Echo, open the weather channel"})
        reply = ws.receive_json()
        assert reply["type"] == "reply" and reply["text"] == "Opening The Weather Channel."
        assert ws.receive_json()["state"] == "idle"
        ws.send_json({"text": "open YouTube"})
        assert "the owner's YouTube?" in ws.receive_json()["text"]
        ws.receive_json()
        ws.send_json({"text": "the loved one's"})
        assert ws.receive_json()["text"] == "Opening the loved one's YouTube."
    assert opened[0] == "https://weather.com/" and "lorid" in opened[1]


def test_play_on_youtube():
    from core import browser
    a = browser.parse_play("Hey Echo, open YouTube and play some Steely Dan.", None, [])
    assert a.play == "steely dan" and "search_query=steely+dan" in a.url and "batts3786" in a.url
    assert browser.parse_play("play some music by the Eagles", None, []).play == "the eagles"
    assert browser.parse_play("play Hotel California on YouTube", None, []).play == "hotel california"
    assert browser.parse_play("play some Steely Dan", None, ["steely dan"]).play == "steely dan"    # listed artist
    assert browser.parse_play("play some Steely Dan", None, []) is None                             # unknown: just talk
    assert browser.parse_play("could you play some blues", None, ["blues"]).play == "blues"        # listed genre
    assert "lorid" in browser.parse_play("open the loved one's YouTube and play Clair de Lune", None, []).url
    assert "lorid" in browser.parse_play("play Clair de Lune on YouTube", "loved_one", []).url
    for t in ("play a game with me", "open youtube", "can you play that again", "let's play cards"):
        assert browser.parse_play(t, None, []) is None, t


def test_play_opens_top_video(monkeypatch):
    from core import browser
    opened = []
    monkeypatch.setattr(browser, "youtube_top", lambda q, r=False, *_: "https://www.youtube.com/watch?v=aQnW-MxAU6U")
    monkeypatch.setattr(browser, "_SCREEN", [2560, 1080])
    monkeypatch.setattr(browser.subprocess, "run", lambda args, **k: opened.append(args[-1]))
    assert browser.run(browser.parse_play("play Steely Dan on YouTube", None, []))
    assert opened == ["https://www.youtube.com/watch?v=aQnW-MxAU6U&authuser=owner@example.com"]
    monkeypatch.setattr(browser, "youtube_top", lambda q, r=False, *_: None)                    # lookup failed → search page
    browser.run(browser.parse_play("play Steely Dan on YouTube", None, []))
    assert "results?search_query=steely+dan" in opened[-1]


def test_natural_music_requests():
    from core import browser
    A = ["steely dan", "dan fogelberg", "blues"]
    for t, want in [("Would you open up a Steely Dan song and listen to it with me?", "steely dan"),
                    ("can we listen to some blues", "blues"), ("let's hear some Dan Fogelberg", "dan fogelberg"),
                    ("find me a Steely Dan song", "steely dan"), ("pull up Hotel California on YouTube", "hotel california")]:
        a = browser.parse_play(t, None, A)
        assert a and a.play == want, t
    for t in ("do you like to listen to blues?", "open up about your day", "listen to me",
              "what is your favourite Steely Dan song?", "can we listen to that again"):
        assert browser.parse_play(t, None, A) is None, t


def test_unrecognised_requests_are_flagged_but_talk_is_not():
    from core import browser
    assert browser.wants_action("open the spotify app and play jazz", [])
    assert browser.wants_action("play the radio", [])
    for t in ("open up about your day", "listen to me", "open the window", "I love you", "can we listen to that again"):
        assert not browser.wants_action(t, []), t


def test_requests_from_the_cat_video_test_log():
    """the owner's 👎 entries from data/training.sqlite, 2026-10-31."""
    from core import browser
    A = ["steely dan", "blues"]
    for text, want, video in [
        ("Play a cat video echo", "cat video", True),
        ("YouTube is open in a browser window. Please play cat videos.", "cat videos", True),
        ("Open YouTube and open the cat videos.", "the cat videos", True),
        ("Can you do me a favor and please open YouTube and play a random cat video?", "cat video", True),
        ("Can you look up some cat videos, like I asked earlier?", "cat videos", True),
        ("Hey Echo, open YouTube and play some Steely Dan", "steely dan", False)]:
        a = browser.parse_play(text, None, A)
        assert a and a.play == want and a.video == video, text
    assert browser.parse_play("Can you do me a favor and please open YouTube and play a random cat video?", None, A).random
    for t in ("look up the history of Epcot", "Open YouTube.", "play a game with me", "the owner's Youtube."):
        assert browser.parse_play(t, None, A) is None, t
    assert browser.wants_action("Can you do me a favor and please open the radio app?", A)   # mid-sentence: still flagged


def test_a_video_plays_without_listening_along(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from core import browser, music
    from core.config import PersonaConfig
    from core.llm import EchoBackend
    from core.server import create_app
    from memory.store import MemoryStore
    picked = []
    monkeypatch.setattr(browser, "youtube_top", lambda q, r=False, *_: picked.append((q, r)) or "https://www.youtube.com/watch?v=aQnW-MxAU6U")
    monkeypatch.setattr(music, "listen", lambda *a, **k: pytest.fail("videos are not listened along to"))
    monkeypatch.setattr(music, "fetch_info", lambda vid: music.Info(id=vid, url="u", title="Funny cats", duration=0.1))
    client = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"text": "Can you do me a favor and please open YouTube and play a random cat video?"})
        assert ws.receive_json() == {"type": "music", "url": "https://www.youtube.com/watch?v=aQnW-MxAU6U", "vid": "aQnW-MxAU6U"}
        r = ws.receive_json()
        assert r["type"] == "reply" and r["text"] == "Okay, finding a cat video on YouTube."
        m = ws.receive_json()
        while m["type"] != "music_stop":                     # the video ends: window closed, mic back on, no comment
            m = ws.receive_json()
    assert picked == [("cat video", True)]


def test_pages_open_on_the_right_half(monkeypatch):   # 2026-11-05: Echo is the left half of the screen
    from core import browser
    opened = []
    monkeypatch.setattr(browser, "_SCREEN", [2560, 1080])
    monkeypatch.setattr(browser.subprocess, "run", lambda args, **k: opened.append(args))
    assert browser.run(browser.Action(say="", url="https://weather.com"))
    assert "--window-position=1280,0" in opened[0] and "--window-size=1280,1080" in opened[0]
