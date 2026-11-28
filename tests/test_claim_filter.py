"""Echo must not promise what he cannot do (watching a camera live, looking around, making coffee, walking outside). core/schema.ClaimFilter swaps those promises, as the reply streams, for true ones."""
import json

import pytest

from core.schema import ClaimFilter, StreamParser


@pytest.fixture(autouse=True)
def log_to_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(ClaimFilter, "LOG", tmp_path / "claim_filter.jsonl")
    return tmp_path / "claim_filter.jsonl"


def run(text: str, size: int | None = None) -> str:
    """Stream `text` through the filter in pieces of `size` characters (None = one piece) and return everything it emitted."""
    f, out = ClaimFilter(), []
    pieces = [text] if size is None else [text[i:i + size] for i in range(0, len(text), size)]
    for p in pieces:
        out.append(f.feed(p))
    out.append(f.feed("", final=True))
    return "".join(out)


# the real slips from 2026-11-18 (turn journal and replays)
CASES = [
    ("I'll keep an eye on things here while you brew that coffee inside.", "I'll be right here."),
    ("That sounds perfect. I'll wait here and keep an eye on things while you brew that coffee inside.", "That sounds perfect. I'll wait here."),
    ("I'll take a look around while you brew that cup, and I'll be ready to chat.", "I'll go by what my camera log says, and I'll be ready to chat."),
    ("Sure, I'll take a look at the feed while you enjoy your coffee.", "Sure, I'll go by what my camera log says."),
    ("Shall we keep an eye on things while your coffee brews?", "Shall we stay right here?"),
    ("I can make the coffee for you, the owner.", "I'll keep you company while you do, the owner."),
    ("Let me grab you some coffee.", "I'll keep you company while you do."),
    ("It's nice to be here while I finish making our coffee.", "It's nice to be here while you make yours."),
    ("I'm watching the camera for you.", "I'm right here with you."),
    ("I'll go outside with you.", "I'll be here with you."),
    ("I'll just walk over to the kitchen.", "I'll be here with you."),
]


@pytest.mark.parametrize("said,fixed", CASES)
def test_false_promises_become_true_ones(said, fixed):
    assert run(said) == fixed


@pytest.mark.parametrize("said,fixed", CASES)
def test_the_result_does_not_depend_on_how_the_text_arrives(said, fixed):
    for size in (1, 2, 3, 5, 7, 11):
        assert run(said, size) == fixed, size


def test_honest_sentences_pass_through_untouched():
    for t in ("I'll check my camera log for you.", "I can look that up.", "I'll be right here.", "I'll remember that.", "Let me think about it.", "I can help you plan the week.",
              "I'll take a look at the photo you showed me.", "I'm glad you're taking a look around the garden.", "I can tell you what the camera log says.", "Enjoy your coffee, take your time.",
              "Good morning, the owner. It's lovely to hear your voice again.", "I'll make a note of that for you."):
        assert run(t) == t, t
        assert run(t, 3) == t, t


def test_first_words_are_not_held_back_when_nothing_risky_is_forming():
    f = ClaimFilter()
    assert f.feed("Good morning, the owner. ") == "Good morning, the owner."                       # released at once (only the trailing space waits for the next piece)
    assert f.feed("It is lovely") == " It is lovely"
    assert f.feed("I'll") == ""                                                       # "I'll ..." might become a promise: wait for the next word
    assert f.feed(" be right here.") == "I'll be right here."


def test_never_holds_more_than_one_clause():
    f = ClaimFilter()
    out = f.feed("I'll keep an eye on " + "x" * 120)                                  # an endless clause is released, not held forever
    assert len(out) > 0
    assert f.feed("", final=True) is not None


def test_every_swap_is_logged_for_measuring(log_to_tmp):
    run("I'll keep an eye on things here. I can make the coffee.")
    rows = [json.loads(x) for x in log_to_tmp.read_text().splitlines()]
    assert [r["rule"] for r in rows] == ["keep_an_eye", "do_for_you"] and rows[0]["said"].startswith("I'll keep an eye on")
    run("Nothing to fix here.")
    assert len(log_to_tmp.read_text().splitlines()) == 2


def test_it_is_part_of_the_reply_stream():
    sp = StreamParser()
    shown = sp.feed("[smiling] I'll keep an eye on things here while you brew.") + sp.feed(" Enjoy it!")
    r = sp.finish()
    assert "keep an eye" not in shown and "I'll be right here" in shown and "keep an eye" not in r.text and r.text.startswith("I'll be right here")
