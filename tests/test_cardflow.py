from core.cardflow import CardFlow


def test_the_directive_sequence_show_replace_restore_close():
    f = CardFlow()
    a = [f.step("Let's talk about Echo Mesh and the tower.", ["mesh coder tower"]),
         f.step("The coordinator needs a restart.", ["mesh coder"]),
         f.step("Anyway, my tomatoes need staking.", ["tomatoes staking"]),           # first turn away: keep (no flicker)
         f.step("The beans are doing well too.", ["beans garden"]),                   # second turn away: close
         f.step("Back to Echo Mesh, is the tower node online?", ["tower node"])]      # the subject returns: restore
    assert [x["action"] for x in a] == ["show", "keep", "keep", "close", "restore"]
    assert a[0]["card"] == a[4]["card"] == "echo-mesh" and a[3]["card"] == "echo-mesh"


def test_replace_and_no_card_for_unmapped_topics():
    f = CardFlow()
    assert f.step("What is the birthday paradox?", [])["action"] == "show"
    r = f.step("Show me the camera on the back door.", ["camera carport"])
    assert r["action"] == "replace" and r["card"] == "home"
    g = CardFlow()
    assert g.step("What should I plant in spring?", ["garden plant spring"])["action"] == "none"


def test_one_weak_topic_hit_does_not_show_a_card():
    f = CardFlow()
    assert f.step("I was thinking about it.", ["tower"])["action"] == "none"      # a single topic-label hit is not enough


def test_asking_about_the_cats_shows_the_home_camera_card():
    """2026-11-24 (the owner): asking about the cats used to show no card at all -- the "home" card's keywords had every
    camera/view word except "cats" itself."""
    for text in ("Show me the cats", "How are the cats", "Where are the cats"):
        assert CardFlow().step(text, ["cats"])["card"] == "home"


def test_2026_11_28_replay_of_the_night_the_cards_did_not_match():
    f = CardFlow()
    assert f.step("Search the vault for the cats", [])["card"] == "knowledge-vault"       # a phrase beats the single word "cats"
    assert CardFlow().step("Can you tell me when the tower is supposed to be on again?", [])["action"] == "none"   # power question, not the mesh
    assert CardFlow().step("Are you aware that you have a coding mesh?", [])["card"] == "echo-mesh"
    assert CardFlow().step("I said coating mesh.", [])["card"] == "echo-mesh"
    assert CardFlow().step("What is today's devotional?", [])["card"] == "church-companion"


def test_a_longer_new_question_does_not_borrow_the_old_subject():
    # the server only passes the previous message for very short follow-ups; here the old card gets no help and starts to close
    f = CardFlow()
    f.step("Explain Psalms 27 to me.", [])
    assert f.step("Are you able to code now?", [])["action"] == "keep"        # first turn away: grace
    assert f.step("What do you know about the lake?", [])["action"] == "close"


def test_a_card_whose_plugin_is_not_loaded_never_shows():
    f = CardFlow()
    assert f.step("Show me the camera on the back door.", [], available={"knowledge-vault"})["action"] == "none"
    assert f.step("Show me the camera on the back door.", [], available={"home"})["card"] == "home"
