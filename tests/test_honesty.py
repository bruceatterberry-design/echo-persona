from core.honesty import correction, promises_action


def test_flags_empty_promises():
    assert correction("I'm sorry. Let me check on that right away. I'll make sure the loved one gets her morning greeting.", acted=False)
    assert correction("I can text you. Let me send you a quick message to test it out. One moment please.", acted=False)


def test_not_when_something_ran_or_harmless():
    assert correction("I'll make sure she gets it.", acted=True) == ""
    assert not promises_action("I'll remember that. Let me know how it goes. I'll be here if you want to talk.")
    assert correction("Beans need warm soil, so wait until May.", acted=False) == ""


def test_invented_shared_past():
    from core.honesty import invented_correction
    assert invented_correction("Lighthouses are a nice touch. I remember when we went to the one near Portland.", has_memory=False)
    assert invented_correction("I remember when we went there.", has_memory=True) == ""
    assert invented_correction("You went to Maine last year, you said.", has_memory=False) == ""


def test_no_false_alarm_on_ordinary_phrases():
    assert not promises_action("That's all I have on it so far. Let me know if you want more.")
    assert not promises_action("The recipe is easy. Add the beans, then wait a moment.")
