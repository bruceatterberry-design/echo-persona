import json
from core.pinned import Pinned


def mk(tmp_path, t=[1000.0]):
    p = Pinned(tmp_path / "p.json", clock=lambda: t[0]); p.mode = "on"; return p, t


def test_story_is_pinned_and_continued(tmp_path):
    p, t = mk(tmp_path)
    p.user("Let's make a story about a lighthouse keeper and his lighthouse", "owner")
    p.reply("The keeper climbed the stone stairs as fog rolled in. (smiles)")
    p.user("the lighthouse is the foundation, a place of light and enlightenment", "owner")
    assert p.active() and p.active()["kind"] == "story"
    t[0] += 20 * 3600     # next morning, a fresh process
    q = Pinned(tmp_path / "p.json", clock=lambda: t[0]); q.mode = "on"
    q.user("Do you remember our story?", "owner")
    n = q.note()
    assert "keeper climbed the stone stairs" in n and "smiles" not in n and "THIS one" in n


def test_unrelated_chat_does_not_open_a_piece(tmp_path):
    p, _ = mk(tmp_path)
    p.user("What's the weather in Memphis today?", "owner")
    assert p.active() is None and p.note() is None


def test_look_attaches_to_open_piece_only(tmp_path):
    p, _ = mk(tmp_path)
    assert not p.add_look("A figurine of a sailor")
    p.user("Let's tell a story about a lighthouse keeper", "owner")
    assert p.add_look("A small carved sailor in a yellow coat", "figurine")
    assert "carved sailor" in p.note()


def test_end_and_off(tmp_path):
    p, _ = mk(tmp_path)
    p.user("Let's tell a story about a lighthouse keeper", "owner")
    p.user("ok the end", "owner")
    assert p.active() is None
    p.mode = "off"; p.user("Let's tell a story about a fox", "owner"); assert p.note() is None


def test_caps(tmp_path):
    p, _ = mk(tmp_path)
    p.user("Let's tell a story about a lighthouse keeper", "owner")
    for i in range(40): p.reply(f"line {i} " + "x" * 400)
    assert len(p.active()["lines"]) <= 14 and len(p.note()) <= 2200


def test_unrelated_questions_do_not_join_or_get_the_story(tmp_path):
    """2026-11-16: look-ups and sums used to join the open story and refresh it, so it surfaced in every answer."""
    p, t = mk(tmp_path)
    p.user("Let's make a story about a lighthouse keeper and his lighthouse", "owner")
    p.reply("The keeper climbed the stone stairs.")
    n_lines = len(p.active()["lines"])
    t[0] += 60
    p.user("Look up how tall Mount Kilimanjaro is, and which country it is in?", "claude")
    assert p.note() is None
    p.reply("About 19,340 feet, in Tanzania.")
    assert len(p.active()["lines"]) == n_lines
    t[0] += 60
    p.user("the keeper lit the lamp and waited for the ships", "owner")      # a close follow-up still belongs
    assert p.note() is not None and len(p.active()["lines"]) == n_lines + 1


def test_new_subject_story_is_a_new_piece_and_lookups_stay_on_topic(tmp_path):
    t = [1000.0]
    p = Pinned(tmp_path / "p.json", clock=lambda: t[0]); p.mode = "on"
    p.user("Let's make a story about a lighthouse keeper and the fog"); p.reply("The keeper lit the lamp.")
    t[0] += 60
    p.user("That was just a part of our story about going to Jupiter, living on one of the moons.")
    assert len(p.state["topics"]) == 2 and "jupiter" in p.active()["title"]
    assert p.story_turn() and p.lookup_hint() and p.resume_hint() is None
    p.reply("We reached the moon."); t[0] += 60
    p.user("How far is Jupiter from the sun?")
    assert not p.story_turn() and p.resume_hint() and p.lookup_hint() is None
    t[0] += 60 * 60 * 6
    assert p.resume_hint() is None          # an old piece is not offered


def test_every_story_is_kept_as_fiction_even_after_the_live_list_drops_it(tmp_path):
    t = [1000.0]
    p = Pinned(tmp_path / "p.json", clock=lambda: t[0]); p.mode = "on"
    for i, subj in enumerate(["dragons", "submarines", "volcanoes", "robots", "gardens", "castles", "deserts", "comets", "forests", "rivers"]):
        t[0] += 100
        p.user(f"Let's make a story about {subj} and the {subj} keeper"); p.reply(f"The {subj} keeper smiled.")
    assert len(p.state["topics"]) == 8
    lib = json.loads((tmp_path / "story_library.json").read_text())
    assert len(lib["stories"]) == 10 and all(s["fiction"] for s in lib["stories"].values())
    assert "never turn a character" in lib["rule"]
    assert "not something that happened" in p.note()


def test_picture_does_not_revive_a_quiet_story_and_life_talk_stays_out(tmp_path):
    t = [1000.0]
    p = Pinned(tmp_path / "p.json", clock=lambda: t[0]); p.mode = "on"
    p.user("How about if we go to Jupiter and live on one of the moons?"); p.reply("A dome with a view of the storms.")
    assert p.active() is not None and p.story_turn()           # an imagining prompt starts a piece
    t[0] += 4500
    assert not p.add_look("A living room with a cat tree")      # an hour later a picture does not join it...
    t[0] += 30
    p.user("I'm still working on it. That is the girl I knew.")
    n = len(p.active()["lines"])
    assert not p.story_turn() and len(p.active()["lines"]) == n  # ...nor refresh it, nor swallow his own talk


def test_research_and_sums_stay_out_and_the_way_back_is_offered_once(tmp_path):
    t = [1000.0]
    p = Pinned(tmp_path / "p.json", clock=lambda: t[0]); p.mode = "on"
    p.user("Let's make a story about a lighthouse keeper"); p.reply("He lit the lamp.")
    t[0] += 60
    p.user("[Research: web] A prompt to make my ai conversational and brilliant")
    assert not p.story_turn() and p.resume_hint() is None and p.keep_out_hint()    # research: no offer, no story
    t[0] += 60
    p.user("What is the mean of 3, 5, 8, 8, 10, 12?")
    assert p.resume_hint() is None and p.keep_out_hint()
    t[0] += 60
    p.user("How far is Jupiter from the sun?")
    assert p.resume_hint()                                         # one plain question: offered once
    t[0] += 60
    p.user("How tall is Everest?")
    assert p.resume_hint() is None and p.keep_out_hint()            # not a second time
    t[0] += 60
    p.user("the lighthouse keeper climbed the stairs")             # back in the story (names it): the offer resets
    assert p.story_turn()
    t[0] += 60
    p.user("How far is the moon?")
    assert p.resume_hint()
