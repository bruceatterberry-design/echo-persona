from core.interrupt import MARK, heard_part, note, stored_text

FULL = "Here are three tips. First, water deeply once a week. Second, stake the plants early. Third, pinch off the suckers. Does that help?"


def test_cut_in_the_middle_is_trimmed_and_marked():
    heard = "Here are three tips. First, water deeply once a week. Second, stake"
    assert heard_part(FULL, heard) == heard
    assert stored_text(FULL, heard).endswith(MARK) and "Third" not in stored_text(FULL, heard)
    n = note(FULL, heard)
    assert "cut off" in n and "stake" in n


def test_everything_heard_or_nothing_usable_changes_nothing():
    assert stored_text(FULL, FULL) == FULL and note(FULL, FULL) == ""
    assert stored_text(FULL, "") == FULL and stored_text(FULL, "Totally different words here") == FULL


def test_small_differences_in_the_windows_text_still_match_on_the_first_words():
    heard = "Here are three tips.  First, water deeply once a week. Second, stake the pl"      # the window cut mid-word; double space
    assert heard_part(FULL, heard).startswith("Here are three tips. First, water deeply once a week. Second,")
