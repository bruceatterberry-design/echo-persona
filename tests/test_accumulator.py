"""Echo Accumulator core: subjects, two separate vaults, voice-first lock, the original-user warning, the interview conversation."""
import json
import pytest

from core import accumulator as A


class FakeStudio:
    def __init__(self, root, kept=0):
        self.root, self.kept = root, kept

    def stats(self):
        return {"kept_prompt_ids": [f"p-{i}" for i in range(self.kept)], "kept_minutes": 1.5}

    def consent(self):
        return {"name": "X"} if (self.root / "consent").exists() else None


@pytest.fixture
def acc(tmp_path):
    ds = tmp_path / "dataset"
    ds.mkdir()
    state = {"kept": 0}
    a = A.Accumulator(ds, tmp_path / "acc", clock=lambda: 1_000_000.0, studio_factory=lambda root: FakeStudio(root, state["kept"]))
    a.state = state
    return a


def test_original_subject_always_exists_and_new_ones_get_two_separate_vaults(acc, tmp_path):
    assert [s["slug"] for s in acc.subjects()] == ["owner"] and acc.subjects()[0]["original"] is True
    s = acc.add_subject("Grandpa Joe", "grandfather")
    assert s["slug"] == "grandpa-joe" and not s["original"]
    fv, iv = acc.vault_root("grandpa-joe"), acc.interviews_dir("grandpa-joe")
    assert fv == tmp_path / "dataset" / "subjects" / "grandpa-joe" and fv.is_dir()
    assert iv == tmp_path / "acc" / "grandpa-joe" / "interviews" and iv.is_dir() and not str(iv).startswith(str(fv)) and not str(fv).startswith(str(tmp_path / "acc"))
    assert acc.vault_root("owner") == tmp_path / "dataset"                       # the original's vault is the Avatar Collector's, as always
    with pytest.raises(A.AccError):
        acc.add_subject("Grandpa Joe")
    for bad in ("", "  ", "Audit", "subjects"):
        with pytest.raises(A.AccError):
            acc.add_subject(bad)


def test_voice_first_lock_and_the_choice_to_go_on_anyway(acc):
    acc.add_subject("the loved one Test")
    p = acc.progress("loved_one-test")
    assert p["voice"]["total"] == 72 and not p["voice"]["done"] and p["unlocked"] == {"voice": True, "face": False, "interview": False, "story": False, "about": False}
    with pytest.raises(A.AccError, match="Voice training comes first"):
        acc.start("interview", "loved_one-test")
    acc.state["kept"] = 72
    assert acc.progress("loved_one-test")["unlocked"]["interview"] is True and acc.progress("loved_one-test")["voice"]["done"]
    acc.state["kept"] = 10
    acc.skip_voice_first("loved_one-test", who="owner")
    assert acc.progress("loved_one-test")["unlocked"]["face"] and acc.audit()[-1]["action"] == "skip_voice_first"


def test_the_original_user_needs_the_warning_acknowledged_and_it_is_logged_with_a_snapshot(acc, tmp_path):
    acc.state["kept"] = 72
    (tmp_path / "dataset" / "raw" / "voice" / "s1").mkdir(parents=True)
    (tmp_path / "dataset" / "raw" / "voice" / "s1" / "take-0001.wav").write_bytes(b"x" * 10)
    with pytest.raises(A.NeedsAck) as e:
        acc.start("interview", "owner")
    w = e.value.warning
    assert w["title"] == "This is the original Echo" and "the owner is the person Echo is today" in w["text"] and "never overwritten or deleted" in w["text"] and w["subject"] == "owner"
    assert acc.active is None and acc.audit() == []                                       # nothing started, nothing logged
    assert "Is that okay" in acc.start("interview", "owner", ack=True, who="owner")
    log = acc.audit()
    assert len(log) == 1 and log[0]["action"] == "interview_interview" and log[0]["by"] == "owner"
    snap = json.loads((tmp_path / "acc" / "snapshots" / log[0]["snapshot"]).read_text())
    assert ["raw/voice/s1/take-0001.wav", 10] in snap["files"]                           # what was there is listed first
    acc.state["kept"] = 72
    acc.add_subject("New Person")
    acc.start("interview", "new-person")                                                  # anyone else: no warning
    assert len(acc.audit()) == 1


def test_the_original_can_never_be_deleted_here_and_others_take_both_vaults_with_them(acc):
    with pytest.raises(A.AccError):
        acc.delete_subject("owner", ack=True)
    acc.add_subject("Temp")
    acc.vault_root("temp").joinpath("raw").mkdir()
    acc.interviews_dir("temp").joinpath("x.jsonl").write_text("{}")
    acc.delete_subject("temp", who="owner")
    assert not acc.vault_root("temp").exists() and not acc.interviews_dir("temp").parent.exists() and "temp" not in [s["slug"] for s in acc.subjects()]
    assert acc.audit()[-1]["action"] == "delete_subject"


def test_interview_asks_consent_first_then_questions_saves_answers_and_never_repeats(acc):
    acc.state["kept"] = 72
    acc.add_subject("Joe")
    first = acc.start("interview", "joe", topic="about_me")
    assert "Is that okay" in first and acc.active["stage"] == "consent"
    r = acc.answer("what?")                                                                # not a clear answer
    assert "yes or no" in r["say"] and acc.interviews_dir("joe").exists() and not list(acc.interviews_dir("joe").glob("*.jsonl"))
    r = acc.answer("Yes, that's fine.")
    assert r["say"].endswith(A.INTERVIEW["about_me"][1][0]) and acc.active["stage"] == "asking"
    r = acc.answer("I'm a retired mechanic.", "joe", "voice")
    assert A.INTERVIEW["about_me"][1][1] in r["say"] and r["followup_for"] == (A.INTERVIEW["about_me"][1][0], "I'm a retired mechanic.")
    rows = [json.loads(x) for f in acc.interviews_dir("joe").glob("*.jsonl") for x in f.read_text().splitlines()]
    assert [x["qid"] for x in rows] == ["consent", "about_me-0"] and rows[1]["answer"] == "I'm a retired mechanic." and rows[1]["speaker"] == "joe" and rows[1]["heard_how"] == "voice"
    acc.stop()
    acc.start("interview", "joe", topic="about_me")
    acc.answer("yes")
    assert acc.active["question"] == A.INTERVIEW["about_me"][1][1]                         # picks up where it left off
    assert acc.progress("joe")["interview"]["answers"] == 1


def test_a_no_records_nothing_and_stop_words_end_it(acc):
    acc.state["kept"] = 72
    acc.add_subject("Joe")
    acc.start("story", "joe")
    r = acc.answer("No, I'd rather not")
    assert r["done"] and acc.active is None and not list(acc.interviews_dir("joe").glob("*.jsonl"))
    acc.start("story", "joe"); acc.answer("yes")
    r = acc.answer("that's enough for today")
    assert r["done"] and acc.active is None


def test_story_time_uses_the_35_avatar_collector_questions_by_age(acc):
    acc.state["kept"] = 72
    acc.add_subject("Joe")
    assert len(A.story_questions()) == 35
    acc.start("story", "joe"); r = acc.answer("yes")
    assert "earliest thing you can remember" in r["say"]                                   # childhood first
    for i in range(3):
        acc.answer(f"story {i}")
    assert acc.progress("joe")["story"]["told"] == 3 and acc.progress("joe")["story"]["total"] == 35


def test_talk_about_asks_the_respondent_with_their_name_and_keeps_each_person_apart(acc):
    acc.state["kept"] = 72
    acc.add_subject("Joe")
    first = acc.start("about", "joe", respondent="the loved one", relationship="wife")
    assert first.startswith("Hello the loved one.") and "Echo of Joe" in first and "Is that okay with you?" in first
    r = acc.answer("Yes"); assert r["say"].endswith("How do you know Joe, and how long have you known each other?")
    acc.answer("Thirty years."); acc.answer("He gets quiet.")
    acc.stop(); acc.start("about", "joe", respondent="Riley", relationship="friend"); r = acc.answer("yes")
    assert "How do you know Joe" in r["say"]                                               # Riley starts at the first question; the loved one's are not his
    acc.answer("Since school.")
    people = {p["name"]: p for p in acc.progress("joe")["about"]["people"]}
    assert people["the loved one"]["answers"] == 2 and people["the loved one"]["relationship"] == "wife" and people["Riley"]["answers"] == 1
    import re
    assert not re.search(r"\b(?:he|she|his|her|him)\b", " ".join(A.ABOUT), re.I) and len(A.ABOUT) == 20      # names only: nothing is guessed about anyone


def test_commands_parse():
    P = A.parse
    assert P("start the Echo interview for Grandpa Joe") == {"kind": "interview", "who": "Grandpa Joe"}
    assert P("Start the interview")["kind"] == "interview" and P("start story time")["kind"] == "story" and P("begin story time with Joe")["who"] == "Joe"
    assert P("stop the interview")["kind"] == "stop" and P("end the interview")["kind"] == "stop"
    assert P("Talk about Joe with the loved one (wife)") == {"kind": "about", "subj": "Joe", "resp": "the loved one", "rel": "wife"}
    assert P("add a subject named Grandpa Joe, my grandfather") == {"kind": "add", "name": "Grandpa Joe", "rel": "grandfather"}
    for no in ("tell me about the interview process", "what is story time", "I want a new subject for my homework", "x" * 300, ""):
        assert P(no) is None


def test_handle_command_and_the_snapshot_for_the_plugin(acc):
    assert "added Grandpa Joe" in acc.handle_command(A.parse("add a subject named Grandpa Joe, my grandfather")) and "Voice Trainer" in acc.handle_command(A.parse("add a subject Mary"))
    assert acc.handle_command({"kind": "stop"}) == "There's no interview running."
    snap = acc.snapshot()
    assert [s["subject"]["slug"] for s in snap["subjects"]] == ["owner", "grandpa-joe", "mary"] and snap["banner"].startswith("Onboarding:") and snap["active"] is None
    assert len(snap["topics"]) == 7 and snap["periods"][0]["id"] == "childhood" and snap["warning"]["ok"].startswith("I understand")


def test_going_on_without_voice_training_is_a_choice_and_is_logged(acc):
    acc.add_subject("Joe")
    assert A.parse("go on without voice training for Joe") == {"kind": "skipvoice", "who": "Joe"}
    with pytest.raises(A.AccError, match="Voice training comes first"):
        acc.start("interview", "joe")
    assert "can go on before the voice training is finished" in acc.handle_command(A.parse("go on without voice training for Joe"), "owner")
    assert "Is that okay" in acc.start("interview", "joe") and acc.audit()[-1]["action"] == "skip_voice_first" and acc.audit()[-1]["by"] == "owner"
