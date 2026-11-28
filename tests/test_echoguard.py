"""core/echoguard.py: Echo no longer answers with the person's own words, or with its previous reply."""
import asyncio

from core import echoguard

USER = "Well, I'm just sitting here at work, I've got a few more hours left"
PREV = "I'm doing well, thanks for asking. Today has been a quiet day, just me and the tower. I've been thinking about the things we've discussed."


async def pieces(text, n=7):
    for i in range(0, len(text), n):
        yield text[i:i + n]


def run(reply, user=USER, prev=PREV, retry_text=None, n=7):
    calls = []

    def retry():
        calls.append(1)
        return pieces(retry_text or "That sounds like a long shift. What are you working on?", n)

    async def go():
        return "".join([x async for x in echoguard.guard(pieces(reply, n), user, prev, retry)])
    return asyncio.run(go()), len(calls)


def test_a_normal_reply_passes_through_unchanged_and_immediately():
    out, calls = run("[smiling] That sounds like a long shift. What are you working on today?")
    assert out == "[smiling] That sounds like a long shift. What are you working on today?" and calls == 0


def test_the_persons_own_words_at_the_start_are_dropped_and_the_reply_goes_on():
    out, calls = run("[smiling] Well, I'm just sitting here at work, I've got a few more hours left. That sounds like a long one, the owner.")
    assert out == "[smiling] That sounds like a long one, the owner." and calls == 0


def test_it_works_whatever_way_the_stream_is_cut_into_pieces():
    full = "Well, I'm just sitting here at work, I've got a few more hours left. It sounds like a long one."
    for n in (1, 2, 3, 5, 11, 40):
        assert run(full, n=n)[0] == "It sounds like a long one."


def test_a_reply_that_is_only_the_persons_words_is_answered_again():
    out, calls = run("Well, I'm just sitting here at work, I've got a few more hours left.")
    assert calls == 1 and out == "That sounds like a long shift. What are you working on?"


def test_a_reply_that_starts_like_its_previous_one_is_stopped_and_redone_once():
    out, calls = run("I'm doing well, thanks for asking. Today has been quiet again.")
    assert calls == 1 and out.startswith("That sounds like a long shift")


def test_the_retry_is_never_checked_against_the_previous_reply_again_and_never_loops():
    out, calls = run("I'm doing well, thanks for asking. Today again.", retry_text="I'm doing well, thanks for asking. Still quiet here.")
    assert calls == 1 and out == "I'm doing well, thanks for asking. Still quiet here."


def test_short_messages_and_ordinary_overlap_are_left_alone():
    assert run("Good morning, the owner! Did you sleep well?", user="Good morning Echo")[0] == "Good morning, the owner! Did you sleep well?"
    assert run("I'm glad to hear that.", prev="")[0] == "I'm glad to hear that."
    assert run("Sure, I can do that.", user="Can you open the garage door for me please")[0] == "Sure, I can do that."


def test_first_letter_and_tag_handling():
    assert echoguard.drop_words("Well, I'm just sitting here. and then more", 5) == "And then more"
    out, _ = run("[thoughtful] Well, I'm just sitting here at work, I've got a few more hours left, and so am I.")
    assert out == "[thoughtful] And so am I."


def test_the_persons_words_said_back_without_their_first_word_or_two_are_dropped_too():
    for n in (1, 3, 7, 40):
        out, calls = run("[smiling] I'm just sitting here at work, I've got a few more hours left. It sounds like a long one.", n=n)
        assert out == "[smiling] It sounds like a long one." and calls == 0
    out, _ = run("Oh, I'm just sitting here at work, I've got a few more hours left, and so am I.")
    assert "sitting here at work" not in out
