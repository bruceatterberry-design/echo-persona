"""11-17 review: the conversation window is per person."""
from core.privacy import person_visible
from memory.store import MemoryStore


def fill(store):
    for role, text, who in (("user", "the loved one: a private worry about her day", "loved_one"), ("assistant", "I'm here for that", None),
                            ("user", "typed note nobody tagged", None), ("assistant", "noted", None),
                            ("user", "the owner: planning a surprise", "owner"), ("assistant", "love it", None)):
        store.add_turn(role, text, who)


def texts(w): return [t["content"] for t in w]


def test_each_person_sees_only_their_own_and_untagged_turns(tmp_path):
    s = MemoryStore(tmp_path / "m.sqlite"); fill(s)
    loved_one = texts(s.turns_window(person="loved_one", separate=True)); owner = texts(s.turns_window(person="owner", separate=True))
    assert "the loved one: a private worry about her day" in loved_one and "I'm here for that" in loved_one and "the owner: planning a surprise" not in loved_one and "love it" not in loved_one
    assert "the owner: planning a surprise" in owner and "love it" in owner and "the loved one: a private worry about her day" not in owner and "I'm here for that" not in owner
    for w in (loved_one, owner): assert "typed note nobody tagged" in w and "noted" in w


def test_unknown_speaker_sees_no_identified_persons_talk(tmp_path):
    s = MemoryStore(tmp_path / "m.sqlite"); fill(s)
    w = texts(s.turns_window(person=None, separate=True))
    assert w == ["typed note nobody tagged", "noted"]


def test_off_means_nothing_changes(tmp_path):
    s = MemoryStore(tmp_path / "m.sqlite"); fill(s)
    assert len(s.turns_window(person="loved_one")) == 6 == len(s.turns_window(person="loved_one", separate=False))


def test_a_reply_goes_with_the_question_it_answers():
    rows = [{"role": "user", "speaker": "loved_one"}, {"role": "assistant", "speaker": None}, {"role": "user", "speaker": "owner"}, {"role": "assistant", "speaker": None}]
    assert person_visible(rows, "owner") == [False, False, True, True]
