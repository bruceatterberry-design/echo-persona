from core.repeats import evaluate


def conv(*pairs):
    out = []
    for u, e in pairs:
        out.append({"role": "user", "text": u})
        out.append({"role": "echo", "text": e} if isinstance(e, str) else {"role": "echo", **e})
    return out


def test_clean_conversation_scores_100():
    r = evaluate(conv(("hi", "Good morning. How did you sleep?"), ("fine", "Glad to hear it. Any plans today?"),
                      ("garden", "Spring is a good time to plant. What are you growing?"), ("beans", "Beans like warm soil, so wait for May.")))
    assert r["score"] == 100


def test_repeated_openers_and_emoji_run():
    msgs = [("look at me", f"I see you clearly now, friend. Detail number {i} is here. \U0001FAE1") for i in range(4)]
    r = evaluate(conv(*msgs))
    assert r["measures"]["opener_repeats"]["count"] >= 3
    assert r["measures"]["emoji"]["longest_same_run"] == 4
    assert r["score"] < 60


def test_near_duplicate_ignored_when_user_repeats_exactly():
    same = "Here it is. In a room of 23 people the chance of a shared birthday is just over fifty percent already."
    assert evaluate(conv(("show me the paradox", same), ("show me the paradox", same)))["measures"]["near_duplicates"]["count"] == 0
    assert evaluate(conv(("show me the paradox", same), ("what about bees", same)))["measures"]["near_duplicates"]["count"] == 1


def test_repeated_question_template_and_photo_ask():
    r = evaluate(conv(("a", "Nice idea. What do you think about adding a hidden cave near the lake?"),
                      ("b", "Sure thing. What do you think about adding a map of the island?"),
                      ("c", "Right. What do you think about adding a symbol for the cave?")))
    assert r["measures"]["question_repeats"]["count"] == 2
    p = evaluate(conv(("hi", "I have a photo from April. Is that you, and what was happening that day?"), ("ok", "Fine."),
                      ("hello again", "I have a photo from July. Is that you?")))
    assert p["measures"]["repeated_asks"]["count"] == 1


def test_unsupported_claim_needs_action_and_shared_life_flagged():
    r = evaluate(conv(("send greeting", "I'll make sure she gets her morning greeting. One moment please.")))
    assert r["measures"]["unsupported_claims"]["count"] == 1
    ok = evaluate(conv(("send greeting", {"text": "I'll make sure she gets her morning greeting.", "action": True})))
    assert ok["measures"]["unsupported_claims"]["count"] == 0
    s = evaluate(conv(("story", "It ties in with the bike rides we take and the songs we listen to together.")))
    assert s["measures"]["shared_life"]["count"] == 1


def test_conversation_bound_questions():
    from core.convrefs import conversation_bound as cb
    said = ["Hi Echo, I'm planning a trip to Maine in October with my brother Sam.", "Sam is driving up from Ohio and I'm flying into Portland.",
            "My dog Pepper hates thunderstorms.", "I can play Oh Susanna but I struggle with bending notes."]
    assert cb("Where is Sam driving from?", said)
    assert cb("And what is the dog's name?", said)
    assert not cb("What is the capital of France?", said)
    assert not cb("Who won the World Series in 2019?", said)
    assert not cb("Where is Sam driving from?", [])


def test_conversation_bound_uses_last_reply_for_pronouns():
    from core.convrefs import conversation_bound as cb
    last = "The camera is on its raccoon path view, so it is not on the back door."
    assert cb("What's the name of the path they're on?", [], last_reply=last)
    assert not cb("What's the capital of France?", [], last_reply=last)


def test_first_things_note():
    from core.convrefs import first_things_note as f
    said = ["I'm planning a trip to Maine with Sam.", "We want to see lighthouses.", "My dog Pepper hates storms."]
    assert "trip to Maine" in f("What was the very first thing I told you today?", said)
    assert f("What is the capital of Maine?", said) == ""
