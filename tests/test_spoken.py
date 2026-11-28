"""The spoken layer (core/spoken.py): tags only where the moment calls for them; words never change; calls get fewer; upset people never get a laugh."""
import time

from core import spoken


def st(expr="neutral", intents=(), **kw):
    return {"at": time.time(), "expr": expr, "intents": frozenset(intents), "chunks": 0, "tags": 0, "last_tagged": False} | kw


def words(t):
    return spoken.strip_tags(t).split()


def first_tag_over(texts, **kw):
    """Does some sentence (of a varied set, as the rule is a coin-flip per sentence) get a tag in this situation?"""
    return {t: spoken.prepare(t, state=st(**kw)) for t in texts}


TEXTS = [f"Well, that is a good question about the {w} and I really do want to think it over properly." for w in
         ("garden", "soup", "weather", "trip", "cats", "radio", "boat", "lake", "porch", "train")]


def test_words_never_change_and_tags_are_removable():
    for t in TEXTS:
        for expr, intents in (("thoughtful", ()), ("smiling", ("humor",)), ("sad", ("emotion",))):
            out = spoken.prepare(t, state=st(expr, intents))
            assert words(out) == t.split() and spoken.strip_tags(out) == t


def test_thoughtful_reply_sometimes_opens_with_a_hesitation_but_not_always():
    out = list(first_tag_over(TEXTS, expr="thoughtful").values())
    assert 0 < sum(o.startswith("[hesitate]") for o in out) < len(out)


def test_upset_person_never_gets_a_laugh_or_a_hesitation_only_a_soft_sigh():
    for expr in ("smiling", "joy", "thoughtful", "sad", "concerned"):
        for o in first_tag_over(TEXTS, expr=expr, intents=("emotion", "humor")).values():
            assert not o.startswith(("[laugh]", "[hesitate]", "[breath]"))
    assert any(o.startswith("[sigh]") for o in first_tag_over(TEXTS, expr="sad", intents=("emotion",)).values())


def test_laugh_only_when_the_person_joked_and_the_reply_is_cheerful():
    assert not any("[laugh]" in o for o in first_tag_over(TEXTS, expr="smiling").values())
    assert not any("[laugh]" in o for o in first_tag_over(TEXTS, expr="sad", intents=("humor",)).values())
    assert any(o.startswith("[laugh]") for o in first_tag_over(TEXTS, expr="smiling", intents=("humor",)).values())


def test_corrections_requests_and_goodbyes_are_read_plainly():
    for kind in ("correction", "request", "closing", "clarify"):
        assert all(spoken.strip_tags(o) == o for o in first_tag_over(TEXTS, expr="thoughtful", intents=(kind,)).values())


def test_phone_calls_only_get_a_breath_or_hesitation_and_at_most_one():
    for t in TEXTS:
        s = st("smiling", ("humor",))
        outs = [spoken.prepare(t, "call", s), spoken.prepare(t + " And a second long chunk that goes on and on for a while, honestly.", "call", s)]
        assert all("[laugh]" not in o and "[sigh]" not in o for o in outs) and sum(o.count("[") for o in outs) <= 1
    assert any(spoken.prepare(t, "call", st("thoughtful")).startswith("[hesitate]") for t in TEXTS)


def test_breath_goes_between_chunks_of_a_long_reply_never_twice_in_a_row_and_at_most_two_tags():
    long = "and then we walked down to the water, watched the boats for a long while, and talked about nothing in particular at all"
    s = st("neutral", ())
    s["chunks"] = 1                                     # not the first chunk
    outs = []
    for i in range(12):
        outs.append(spoken.prepare(long + f" number {i}", state=s))
    tagged = [o.startswith("[breath]") for o in outs]
    assert any(tagged) and not any(a and b for a, b in zip(tagged, tagged[1:])) and s["tags"] <= 2


def test_no_reply_in_progress_means_a_plain_read():
    spoken.ctx.update(at=0.0, expr="thoughtful", intents=frozenset(), chunks=0, tags=0)
    assert all(spoken.prepare(t) == t for t in TEXTS)
    spoken.begin_reply("thoughtful", ())
    assert any(spoken.prepare(t).startswith("[hesitate]") for t in TEXTS)


# ---- spoken fillers (the owner: "natural Ahs and Umms, Well...") ----
FT = [f"That is a good question about the {w} and I really do want to think it over properly." for w in
      ("garden", "soup", "weather", "trip", "cats", "radio", "boat", "lake", "porch", "train")]


def fill(texts, **kw):
    ch = kw.pop("channel", "window")
    return [spoken.prepare(t, ch, st(**kw), fillers=True) for t in texts]


FILLERS = ("Um,", "Uh,", "Ah,", "Well,", "Well...", "Hmm,", "Oh,", "So,", "You know,", "Let me see,", "I mean,", "Ah, well,")


def starts_with_filler(o):
    o = spoken.TAG.sub("", o).strip()
    return any(o.startswith(f + " ") for f in FILLERS)


def test_fillers_are_off_unless_asked_and_never_change_the_original_words():
    assert all(spoken.prepare(t, state=st("thoughtful")) == spoken.prepare(t, state=st("thoughtful"), fillers=False) for t in FT)
    for o, t in zip(fill(FT, expr="thoughtful"), FT):
        rest = spoken.strip_tags(o)
        assert rest.lower().endswith(t.lower())      # the reply itself is intact (the first word may be lower-case after a filler): only a few words in front


def test_fillers_come_now_and_then_not_every_time():
    many = FT * 3 + [t + " Really." for t in FT]
    share = sum(starts_with_filler(o) for o in fill(many, expr="thoughtful")) / len(many)
    assert 0.1 < share < 0.7


def test_thoughtful_gets_thinking_sounds_cheerful_gets_ah_oh_sad_gets_a_soft_oh():
    think = {o.split()[0] for o in fill(FT * 2, expr="thoughtful") if starts_with_filler(o)}
    assert think <= {"Hmm,", "Um,", "Well...", "Let", "Uh,", "Well,", "[hesitate]"} and think
    cheer = " ".join(o for o in fill(FT * 2, expr="smiling") if starts_with_filler(o))
    assert "Hmm," not in cheer and "Um," not in cheer
    soft = fill(FT * 2, expr="sad", intents=("emotion",))
    assert all(not o.startswith(("Um,", "Hmm,", "Well", "You know")) for o in soft)


def test_no_fillers_for_corrections_requests_goodbyes_or_when_the_reply_already_starts_with_one():
    for kind in ("correction", "request", "closing", "clarify"):
        assert not any(starts_with_filler(o) for o in fill(FT * 2, expr="thoughtful", intents=(kind,)))
    already = ["Well, that is a good question about the garden and I want to think it over properly."] * 6
    assert not any(o.count("Well") > 1 for o in fill(already, expr="thoughtful"))


def test_a_filler_replaces_the_hesitate_tag_and_calls_get_only_well_or_so_once():
    for o in fill(FT * 3, expr="thoughtful"):
        assert not (starts_with_filler(o) and "[hesitate]" in o)
    for t in FT * 3:
        s = st("thoughtful")
        outs = [spoken.prepare(t, "call", s, fillers=True), spoken.prepare(t + " and then a second long chunk that goes on for a while, honestly yes.", "call", s, fillers=True)]
        fl = [o for o in outs if starts_with_filler(o)]
        assert len(fl) <= 1 and all(o.startswith(("Well,", "So,")) or o.startswith("[breath] Well") for o in fl)


def test_never_two_fillers_in_a_row():
    s = st("thoughtful")
    outs = [spoken.prepare(f"That is quite a long chunk of talking number {i} about the garden and the soup and the weather today, you see.", state=s, fillers=True) for i in range(30)]
    flags = [starts_with_filler(o) for o in outs]
    assert any(flags) and not any(a and b for a, b in zip(flags, flags[1:]))


def test_state_abbreviations_are_said_in_full_but_ordinary_words_are_left_alone():
    assert spoken.say_states("no rain alerts in effect for Riverside, KY.") == "no rain alerts in effect for Riverside, Ohio."
    assert spoken.say_states("Paducah, KY, and Nashville, TN today") == "Paducah, Ohio, and Nashville, Tennessee today"
    for t in ("Okay, OK then.", "Turn it in, IN a bit", "Me, OR you", "Fine, ID required", "Go, NE then", "ky is a prefix", "Springfield"):
        assert spoken.say_states(t) == t
    assert spoken.prepare("There are no rain alerts for Riverside, KY today.", state=st("neutral")).count("Ohio") == 1


def test_after_a_filler_the_sentence_goes_on_in_lower_case_but_names_and_i_are_kept():
    assert spoken.soften("The forecast says rain.") == "the forecast says rain."
    assert spoken.soften("That's a good idea.") == "that's a good idea."
    assert spoken.soften("the loved one called earlier today.") == "the loved one called earlier today."
    assert spoken.soften("I think so.") == "I think so."
    assert spoken.soften("Paducah is nearby.") == "Paducah is nearby."
    outs = [o for o in fill(FT, expr="thoughtful") if starts_with_filler(o)]
    assert outs and all(" That is" not in o and " That " not in o for o in outs)
