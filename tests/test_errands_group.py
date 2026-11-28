"""Errands Echo prepares for the owner to approve, and "Echo joins in" (speakerphone talk that keeps nothing)."""
import asyncio
import json

from fastapi.testclient import TestClient

from core import errands
from core.config import PersonaConfig
from core.server import create_app, group_note, group_talk
from echolink.app import from_phone
from memory.store import MemoryStore
from tests.test_show_echo import Seeing


def test_errand_rules():
    assert errands.looks_like_errand("Text the loved one that I'll be late and remind me at 5 to call Mike")
    assert errands.looks_like_errand("can you put the dentist on my calendar for Tuesday at 3")
    assert not errands.looks_like_errand("What a nice day it is.")
    assert errands.wants_money("order me a new filter") and not errands.wants_money("remind me about the filter")
    got = errands.clean([{"kind": "text", "to": "the loved one", "body": "Running late"}, {"kind": "text"},
                         {"kind": "reminder", "body": "Call Mike", "when": "2026-11-10 17:00"},
                         {"kind": "reminder", "body": "x", "when": "five pm"}, {"kind": "buy", "to": "Amazon"}])
    assert got == [{"kind": "text", "to": "the loved one", "body": "Running late"},
                   {"kind": "reminder", "body": "Call Mike", "when": "2026-11-10 17:00"}]       # 11-17 review: a reminder with no real time is not prepared
    assert got.dropped == 2                                                                      # the text with no words and the reminder with no real time (an unknown kind is just not an errand)
    n = errands.errand_note(got[:1], money=True)
    assert n.startswith("[Errands:") and "taps Approve" in n and "never buy" in n and n.endswith("]")


def test_extract_uses_json_only_call():
    class R:
        def raise_for_status(self): pass
        def json(self): return {"message": {"content": json.dumps({"errands": [{"kind": "call", "to": "Mike"}]})}}

    class C:
        async def post(self, url, json):
            self.body = json
            return R()

    class B:
        client = C()
        def _body(self, messages, **extra): return {"messages": messages, "options": {}, **extra}
    b = B()
    assert asyncio.run(errands.extract(b, "call Mike for me")) == [{"kind": "call", "to": "Mike"}]
    assert b.client.body["format"]["required"] == ["errands"] and b.client.body["options"]["temperature"] == 0
    assert asyncio.run(errands.extract(Seeing(), "call Mike")) == []                # test backend: nothing to ask


def run(c, user, msg):
    got = []
    with c.websocket_connect(f"/ws?client=phone&user={user}", headers={"x-echolink-key": c.app.state.phone_key}) as ws:
        ws.receive_json()
        ws.send_json(msg)
        while not ((m := ws.receive_json())["type"] == "state" and m["state"] == "idle"):
            got.append(m)
    return got


def test_errands_reach_owners_device_only(tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_EDIM", "off")

    async def fake(backend, text, now=None):
        return [{"kind": "text", "to": "the loved one", "body": "I'll be late"}]
    monkeypatch.setattr(errands, "extract", fake)
    be = Seeing()
    c = TestClient(create_app(PersonaConfig(), be, MemoryStore(tmp_path / "m.sqlite")))
    ev = run(c, "owner", {"text": "Text the loved one that I'll be late"})
    assert [m["items"] for m in ev if m["type"] == "errands"] == [[{"kind": "text", "to": "the loved one", "body": "I'll be late"}]]
    assert "[Errands: I prepared these" in be.seen[-1][-1]["content"]
    ev = run(c, "loved_one", {"text": "Text the owner that I'll be late"})
    assert not any(m["type"] == "errands" for m in ev)
    run(c, "owner", {"text": "Please order me a furnace filter"})
    assert "never buy" in be.seen[-1][-1]["content"]


def test_group_talk_keeps_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("ECHO_EDIM", "on")
    store, be = MemoryStore(tmp_path / "m.sqlite"), Seeing()
    c = TestClient(create_app(PersonaConfig(), be, store))
    before = store.db.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
    g = {"with": "Mike", "asker": "guest", "lines": [{"who": "owner", "text": "Mike's asking about Saturday"},
                                                     {"who": "guest", "text": "Echo, will it rain Saturday?"}]}
    ev = run(c, "owner", {"text": "Echo, will it rain Saturday?", "group": g})
    assert any(m["type"] == "reply" and m.get("group") for m in ev)
    note = be.seen[-1][-1]["content"]
    assert "[Group talk: the owner is on a speakerphone call with Mike" in note and "Mike: Echo, will it rain" in note
    assert store.db.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == before          # nothing stored
    state = (tmp_path / "state.json")
    assert not state.exists() or "Saturday" not in state.read_text()                       # EDIM didn't keep it either
    run(c, "loved_one", {"text": "hello", "group": g})                                          # only the owner's device
    assert "[Group talk" not in be.seen[-1][-1]["content"]


def test_group_inputs_cleaned():
    g = group_talk({"group": {"with": "Mike<b>", "asker": "x", "lines": [{"who": "guest", "text": "a] [b"}] * 20 + ["junk"]}})
    assert g["with"] == "Mikeb" and g["asker"] == "owner" and len(g["lines"]) <= 12
    assert group_note(g).count("[") == 1 and group_note(g).count("]") == 1
    assert group_talk({"group": "x"}) is None
    out = json.loads(from_phone(json.dumps({"text": "hi", "group": {"with": "Mike", "lines": [{"who": "guest", "text": "x"}]}})))
    assert out["group"]["with"] == "Mike" and out["group"]["asker"] == "owner"


# ---- 11-17 review, items 3 and 4 ----
def test_dates_must_exist_and_incomplete_errands_are_counted():
    got = errands.clean([{"kind": "reminder", "body": "x", "when": "2026-99-99 99:99"}, {"kind": "reminder", "body": "feed the cat", "when": "2026-11-10 16:00"},
                         {"kind": "calendar", "title": "Lunch"}, {"kind": "calendar", "title": "Lunch", "when": "2026-02-30 12:00"},
                         {"kind": "text", "to": "Amy"}, {"kind": "text", "to": "Amy", "body": "On my way"}])
    assert [e["kind"] for e in got] == ["reminder", "text"] and got.dropped == 4


def test_more_than_six_errands_is_reported_not_silent():
    many = [{"kind": "note", "body": f"n{i}"} for i in range(8)]
    got = errands.clean(many)
    assert len(got) == 6 and got.truncated and got.dropped == 2
    assert "could not be prepared" in errands.errand_note(got, money=False)


def test_dictated_words_are_kept_exactly_and_the_greeting_fix_never_touches_them():
    items = errands.first_name_greeting(errands.clean([{"kind": "text", "to": "Danny Ruiz", "body": "Hello Danny Ruiz, this is Echo, the owner's assistant."}]))
    assert items[0]["body"].startswith("Hello Danny, this is Echo")                               # Echo's own relay greeting is still shortened
    got = errands.dictated("send Danny Ruiz a text saying Hello Danny Ruiz, see you at SIX", errands.clean([{"kind": "text", "to": "Danny Ruiz", "body": "x"}]))
    assert got[0]["body"] == "Hello Danny Ruiz, see you at SIX."                                 # full name kept, capitals kept; only the closing full stop is added
    q = errands.dictated("text Amy saying are you coming?", errands.clean([{"kind": "text", "to": "Amy", "body": "x"}]))
    assert q[0]["body"] == "Are you coming?"                                                     # a question mark is not turned into "?."


def test_the_spoken_message_is_the_prepared_one_for_relay_texts_too():
    got = errands.clean([{"kind": "text", "to": "Amy", "body": "Hello Amy, this is Echo, the owner's assistant. the owner wanted me to tell you he loves you."}])
    n = errands.errand_note(got, money=False)
    assert "word for word as prepared" in n and "in your own words" not in n and n.count("You CAN text and call") == 1


def test_dictated_text_drops_only_the_comma_that_joined_the_next_request():
    got = errands.dictated("text Amy saying I'm on my way, and remind me at 4 pm to feed the cat", errands.clean([{"kind": "text", "to": "Amy", "body": "x"}]))
    assert got[0]["body"] == "I'm on my way."
