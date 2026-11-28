from core.schema import EmojiFilter, StreamParser, emoji_policy


def test_factual_gets_no_emoji():
    assert emoji_policy([], "What is 17 times 23?")[0] == 0
    assert emoji_policy([], "How many moons does Mars have?")[0] == 0


def test_rate_about_one_in_three():
    assert emoji_policy(["Sure thing 😊", "Okay."], "tell me about your day")[0] == 0   # one of the last two had one
    assert emoji_policy(["Sure.", "Okay."], "tell me about your day")[0] == 1


def test_feeling_lifts_the_rate_cap_but_not_repeats():
    n, avoid = emoji_policy(["Glad to help 😊", "Yes 😊"], "Thanks, that was really helpful!")
    assert n == 1 and "😊" in avoid


def test_filter_keeps_one_and_drops_repeats():
    f = EmojiFilter(1, {"😊"})
    assert f.feed("Nice 😊 really 🌟 good 🌟") == "Nice  really 🌟 good "


def test_filter_zero_removes_all():
    assert EmojiFilter(0).feed("Hello 😊!") == "Hello !"


def test_parser_applies_filter():
    p = StreamParser(emoji=EmojiFilter(0))
    out = p.feed("[smiling] It is 391. 😊")
    assert "😊" not in out and "391" in out
    assert "😊" not in p.finish().text


def test_default_parser_unchanged():
    p = StreamParser()
    p.feed("Hello 😊")
    assert "😊" in p.finish().text
