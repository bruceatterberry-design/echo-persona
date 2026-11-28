import json
import zipfile

from core import answers as a
from core import chatimport as ci


def _gpt():
    def node(i, parent, role, text, kids):
        return {"id": i, "parent": parent, "children": kids, "message": {"author": {"role": role}, "content": {"parts": [text]}}}
    return [{"id": "c1", "title": "t", "current_node": "n4", "mapping": {
        "n0": {"id": "n0", "parent": None, "children": ["n1"], "message": None},
        "n1": node("n1", "n0", "user", "How do I teach color matching to a student named Sam Jones?", ["n2"]),
        "n2": node("n2", "n1", "assistant", "Start with two colors and use errorless learning, then add more colors slowly.", ["n3"]),
        "n3": node("n3", "n2", "user", "what is the capital of Ohio", ["n4"]),
        "n4": node("n4", "n3", "assistant", "The capital of Ohio is Frankfort, on the Ohio River.", [])}}]


def _zip(tmp_path, name, files):
    p = tmp_path / name
    with zipfile.ZipFile(p, "w") as z:
        for n, d in files.items():
            z.writestr(n, json.dumps(d))
    return p


def test_wants_import():
    for t in ("import ChatGPT", "Hey Echo, import Chat GPT", "please import chat gtp", "import my chatgpt history"):
        assert ci.wants_import(t) == "chatgpt", t
    assert ci.wants_import("Echo, import Muse") == "muse" and ci.wants_import("import meta AI") == "muse"
    assert ci.wants_import("I want to import some flour") is None


def test_parse_chatgpt():
    pairs = ci.parse_chatgpt(_gpt())
    assert len(pairs) == 2 and "Frankfort" in pairs[1][2]


def test_run_chatgpt_scrubs_loved_one_and_is_private(tmp_path, monkeypatch):
    z = _zip(tmp_path, "export.zip", {"conversations.json": _gpt(), "user.json": {"email": "x"}})
    monkeypatch.setattr(ci, "candidates", lambda s, r: [z])
    roster = tmp_path / "roster.json"
    roster.write_text(json.dumps([{"name": "Sam Jones", "code": "Student A"}]))
    b = a.Book(tmp_path / "a.sqlite")
    say = ci.run("chatgpt", "loved_one", b, tmp_path, roster)
    assert "kept 2" in say
    hit = b.find("what is the capital of Ohio", speaker="loved_one")
    assert hit and "Frankfort" in hit["answer"]
    assert b.find("what is the capital of Ohio", speaker="owner") is None      # the loved one's history is hers
    assert b.find("what is the capital of Ohio") is None
    assert all("Sam" not in i["question"] for i in b.items())
    assert "kept 0 new" in ci.run("chatgpt", "loved_one", b, tmp_path, roster)
    assert b.count() == 2                                                           # a second import adds nothing


def test_run_rules(tmp_path, monkeypatch):
    b = a.Book(tmp_path / "a.sqlite")
    monkeypatch.setattr(ci, "candidates", lambda s, r: [])
    assert "Who's asking" in ci.run("chatgpt", None, b, tmp_path)
    assert "the owner's account" in ci.run("muse", "loved_one", b, tmp_path)
    assert "Settings" in ci.run("chatgpt", "owner", b, tmp_path)


def test_parse_meta_thread_with_muse():
    data = {"messages": [
        {"sender_name": "the owner", "timestamp_ms": 1, "content": "How far is the moon from Earth in miles"},
        {"sender_name": "Meta AI", "timestamp_ms": 2, "content": "The Moon is about 238,900 miles from Earth on average."}],
        "participants": [{"name": "the owner"}, {"name": "Meta AI"}], "title": "Meta AI"}
    other = {"messages": [{"sender_name": "the loved one", "timestamp_ms": 1, "content": "what time is dinner tonight"},
                          {"sender_name": "the owner", "timestamp_ms": 2, "content": "six thirty works for me tonight"}], "participants": [{"name": "the loved one"}]}
    pairs = ci.parse_meta({"threads": [data, other]})
    assert len(pairs) == 1 and "238,900" in pairs[0][2]


def test_run_muse_only_owner(tmp_path, monkeypatch):
    data = {"messages": [{"sender_name": "the owner", "timestamp_ms": 1, "content": "How far is the moon from Earth in miles"},
                         {"sender_name": "Muse", "timestamp_ms": 2, "content": "The Moon is about 238,900 miles from Earth on average."}],
            "participants": [{"name": "Muse"}]}
    z = _zip(tmp_path, "facebook-owner.zip", {"your_activity/ai.json": data})
    monkeypatch.setattr(ci, "candidates", lambda s, r: [z])
    b = a.Book(tmp_path / "a.sqlite")
    assert "kept 1" in ci.run("muse", "owner", b, tmp_path)
    assert b.find("how far is the moon from Earth in miles", speaker="owner")
