"""Echo Accumulator through the real conversation loop and the Avatar Collector endpoints: the voice-first lock, the original-user warning, interviews kept
out of Echo's memory, separate vaults, and another person's recordings never touching the original's personality or memory."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from core import accumulator as A
from core.config import PersonaConfig
from core.llm import EchoBackend
from core.server import create_app
from memory.store import MemoryStore


@pytest.fixture
def env(tmp_path, monkeypatch):
    ds = tmp_path / "dataset"
    ds.mkdir()
    monkeypatch.setattr(A, "VOICE_REQUIRED_DEFAULT", 0)                 # voice-first is tested on its own; here the lock is already open
    store = MemoryStore(tmp_path / "m.sqlite")
    client = TestClient(create_app(PersonaConfig(dataset_root=str(ds)), EchoBackend(), store))
    return client, store, ds, tmp_path


def talk(ws, text):
    ws.send_json({"text": text})
    out = []
    while True:
        m = ws.receive_json()
        out.append(m)
        if m.get("type") == "state" and m.get("state") == "idle":
            return out


def said(msgs):
    return next(m["text"] for m in msgs if m.get("type") == "reply")


def test_voice_first_then_a_new_person_is_interviewed_and_none_of_it_enters_echos_memory(tmp_path, monkeypatch):
    ds = tmp_path / "dataset"; ds.mkdir()
    store = MemoryStore(tmp_path / "m.sqlite")
    client = TestClient(create_app(PersonaConfig(dataset_root=str(ds)), EchoBackend(), store))        # the real 72-sentence lock
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        assert "added Grandpa Joe" in said(talk(ws, "add a subject named Grandpa Joe, my grandfather"))
        assert "Voice training comes first for Grandpa Joe: 72 sentences" in said(talk(ws, "start the Echo interview for Grandpa Joe"))
    assert (ds / "subjects" / "grandpa-joe").is_dir() and (tmp_path / "accumulator" / "grandpa-joe" / "interviews").is_dir()


def test_interview_flow_saves_answers_in_its_own_vault_and_not_in_echos_conversation(env):
    client, store, ds, tmp = env
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        talk(ws, "add a subject named Joe")
        first = said(talk(ws, "start the interview for Joe"))
        assert "Is that okay?" in first and "(echo)" not in first
        q = said(talk(ws, "Yes, that's fine"))
        assert A.INTERVIEW["about_me"][1][0] in q
        talk(ws, "I'm a retired mechanic from Riverside and I love fishing.")
        assert "Okay, I've stopped the interview" in said(talk(ws, "stop the interview"))
        assert client.get("/api/accumulator/snapshot").json()["active"] is None
        talk(ws, "I'm a retired mechanic")                                                   # no interview running: this is ordinary conversation again, not an answer
    rows = [json.loads(x) for f in (tmp / "accumulator" / "joe" / "interviews").glob("*.jsonl") for x in f.read_text().splitlines()]
    assert [r["qid"] for r in rows] == ["consent", "about_me-0"] and rows[1]["answer"].startswith("I'm a retired mechanic from Riverside")
    turns = " ".join(t["content"] for t in store.recent_turns(50))
    assert "retired mechanic from Riverside" not in turns and "Is that okay?" not in turns and "Yes, that's fine" not in turns      # nothing reached Echo's memory pipeline
    assert len(list((tmp / "accumulator" / "joe" / "interviews").glob("*.jsonl"))) == 1 and sum(1 for f in (tmp / "accumulator" / "joe" / "interviews").glob("*.jsonl") for _ in f.read_text().splitlines()) == 2   # the later chat was not saved as an answer


def test_the_original_user_gets_the_warning_and_it_is_acknowledged_and_logged(env):
    client, store, ds, tmp = env
    (ds / "raw" / "voice" / "s1").mkdir(parents=True)
    (ds / "raw" / "voice" / "s1" / "take-0001.wav").write_bytes(b"x")
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        w = said(talk(ws, "start the Echo interview"))
        assert "This is the original Echo" in w and "the owner is the person Echo is today" in w and 'Say "I understand, add to the original"' in w
        assert not (tmp / "accumulator" / "audit.jsonl").exists()                           # nothing happened yet
        assert "Okay, I left the original as it is." == said(talk(ws, "cancel"))
        said(talk(ws, "start the interview for the owner"))
        assert "Before we start" in said(talk(ws, "I understand, add to the original"))
    log = [json.loads(x) for x in (tmp / "accumulator" / "audit.jsonl").read_text().splitlines()]
    assert len(log) == 1 and log[0]["action"] == "interview_interview" and log[0]["subject"] == "owner"
    snap = json.loads((tmp / "accumulator" / "snapshots" / log[0]["snapshot"]).read_text())
    assert ["raw/voice/s1/take-0001.wav", 1] in snap["files"]


def test_a_crisis_phrase_during_an_interview_stops_it_and_the_safety_answer_comes_first(env):
    client, store, ds, tmp = env
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        talk(ws, "add a subject named Joe"); talk(ws, "start the interview for Joe"); talk(ws, "yes")
        assert "988" in said(talk(ws, "I want to end my life"))
        assert client.get("/api/accumulator/snapshot").json()["active"] is None            # the interview is over; ordinary conversation resumes (gently, per the care window)
        assert not any(q in said(talk(ws, "hello again")) for _, qs in A.INTERVIEW.values() for q in qs)


def test_avatar_collector_endpoints_use_the_subjects_own_vault_and_the_original_is_unchanged(env):
    client, store, ds, tmp = env
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        talk(ws, "add a subject named Joe")
    assert client.get("/api/studio/status").json()["dataset_root"] == str(ds)                    # no subject: the original, as always
    assert client.get("/api/studio/status?subject=owner").json()["dataset_root"] == str(ds)
    j = client.get("/api/studio/status?subject=joe").json()
    assert j["dataset_root"] == str(ds / "subjects" / "joe") and j["subject"] == "joe" and j["consent"] is None
    assert client.get("/api/studio/status?subject=nobody").status_code == 404
    client.post("/api/studio/consent?subject=joe", json={"name": "Joe Smith"})
    assert (ds / "subjects" / "joe" / "consent" / "voice-consent.json").exists() and not (ds / "consent" / "voice-consent.json").exists()   # his own consent, in his own vault
    assert client.get("/api/studio/status?subject=joe").json()["consent"]["name"] == "Joe Smith" and client.get("/api/studio/status").json()["consent"] is None


def test_another_persons_phone_recordings_never_reach_the_originals_memory_or_personality(env, monkeypatch):
    client, store, ds, tmp = env
    from processing import ingest
    seen = []
    monkeypatch.setattr(ingest, "process_all", lambda root, stt, progress=None, on_memory=None: seen.append((str(root), on_memory)) or [{"sid": "x"}])
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        talk(ws, "add a subject named Joe")
    client.post("/api/phone/process?subject=joe")
    for _ in range(100):
        if not client.get("/api/phone/process?subject=joe").json()["running"]:
            break
        time.sleep(0.05)
    assert seen == [(str(ds / "subjects" / "joe"), None)]                                  # his vault; no memory suggestions; (and no personality update, no face preview)


def test_the_snapshot_for_the_plugin_has_the_warning_banner_and_subjects(env):
    client, store, ds, tmp = env
    s = client.get("/api/accumulator/snapshot").json()
    assert s["banner"].startswith("Onboarding:") and s["subjects"][0]["subject"]["slug"] == "owner" and s["warning"]["title"] == "This is the original Echo"


def test_the_plugin_dialog_sends_its_acknowledgement_with_the_action(env):
    client, store, ds, tmp = env
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        assert "Before we start" in said(talk(ws, "I understand, add to the original: start the Echo interview for the owner"))
        assert "Before we start" not in said(talk(ws, "I understand, add to the original: what is the weather"))      # only real onboarding actions
    log = [json.loads(x) for x in (tmp / "accumulator" / "audit.jsonl").read_text().splitlines()]
    assert len(log) == 1 and log[0]["subject"] == "owner"
