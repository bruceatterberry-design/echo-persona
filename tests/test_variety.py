from core.variety import note


def test_quiet_when_varied():
    assert note(["Good morning. How did you sleep?", "Spring is a good time to plant beans.", "Beans like warm soil, so wait until May."]) == ""


def test_names_repeated_closers_and_praise():
    r = ["Nice plan, the lake sounds great. Let me know if you need help with the route.",
         "I love how you think about it. Let me know if you want me to look at hotels.",
         "I love how it all connects. Let me know if you need anything else."]
    n = note(r)
    assert "Let me know" in n and "love" in n and n.startswith("[Variety")


def test_repeated_opener_and_question_shape():
    r = ["I see you clearly now, friend. The room is bright.", "I see you clearly now, again. The desk is tidy.",
         "Sure. What do you think about adding a map?", "Fine. What do you think about adding a symbol?"]
    n = note(r)
    assert "i see you" in n and "What do you think" in n


def test_needs_two_replies():
    assert note(["Let me know if you need help."]) == ""


def test_speaker_change_note():
    from core.variety import speaker_note
    assert speaker_note("owner", "owner") == "" and speaker_note(None, "unknown") == ""
    n = speaker_note("owner", "loved_one")
    assert "the owner" in n and "the loved one" in n
    assert "haven't identified" in speaker_note("owner", None)


def test_goodbye_is_not_a_lull_for_a_question():
    from memory.curiosity import lull
    assert not lull("Good night.") and not lull("Okay, I'm going to bed") and not lull("stop listening") and not lull("Thanks, that's all")
    assert lull("Yeah, it was a nice day")
