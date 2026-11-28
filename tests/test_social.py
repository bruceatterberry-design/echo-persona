"""CA 2.0 Phase 5: speaker-aware names, social notes (core/social.py, core/schema.py)."""
import time

from core import social
from core.schema import StreamParser


def stream(text, **kw):
    p = StreamParser(**kw)
    out = "".join(p.feed(text[i:i + 3]) for i in range(0, len(text), 3))   # tiny pieces, like the model streams
    p.finish()
    return out + p.leftover


def test_names_follow_who_is_speaking():
    unknown = stream("Hello, the loved one. You're talking with Echo. It feels good to see you again, the loved one. "
                     "the loved one's garden looks lovely, the owner.", block_names=social.blocked_names("unknown"))
    assert unknown.strip() == "Hello. You're talking with Echo. It feels good to see you again. the loved one's garden looks lovely."
    owner = stream("That is a wonderful question, the loved one, but I need to be honest.", block_names=social.blocked_names("owner"))
    assert owner.strip() == "That is a wonderful question, but I need to be honest."
    loved_one = stream("Yes, the owner, I remember. the owner built me.", block_names=social.blocked_names("loved_one"))
    assert loved_one.strip() == "Yes, I remember. the owner built me."                 # a mention, not addressing her
    assert stream("Good morning, the owner!", block_names=social.blocked_names("owner")).strip() == "Good morning!"   # 2026-11-24: the owner is not one of Echo's kids
    assert stream("Hi, the loved one.", block_names=social.blocked_names(None)).strip() == "Hi, the loved one."   # typed: as before


def turns(*pairs, ago=60):
    now = time.time()
    return [{"role": r, "content": c, "ts": now - ago} for r, c in pairs]


def test_misplaced_item_gets_an_engagement_note_not_treated_as_grief():
    """2026-11-24 (the owner, measured, scripts/eval_social.py): inconsistent -- generic sympathy in one run, real
    engagement in another, for the same small frustration. Not grief: SAD/BRUSH_OFF must not also fire here."""
    for yes in ("I can't remember where I put my glasses.", "I can't find my keys.", "I lost my glasses.",
                "Where did I put my wallet?", "I forgot where I left my phone."):
        n = social.note(yes, [])
        assert "think it through" in n and "not grief" in n, yes
    for no in ("My brother passed away.", "I'm fine, really.", "I can't find the words to say how I feel.",
               "I can't find a good restaurant nearby."):
        assert "think it through" not in social.note(no, []), no


def test_social_notes():
    sad = turns(("user", "My brother passed away last month."), ("assistant", "I'm so sorry."))
    n = social.note("I'm fine, really.", sad)
    assert n.startswith("[Social note:") and "brother passed away" in n and "good to hear" in n
    assert social.note("I'm fine, really.", turns(("user", "We went to the lake."))) == ""          # nothing painful
    assert social.note("I'm fine, really.", turns(("user", "My brother passed away."), ago=3 * 86400)) == ""   # long ago
    assert social.note("I'm fine now that we have talked about all of the plans for the garden and the fence", sad) == ""
    p = social.note("It's freezing in here.", [])
    assert "can't change heat" in p and "never offer" in p
    assert social.note("Tell me about the freezer aisle", []) == ""


def test_notes_never_stay_in_the_history():
    from core.server import strip_hints
    sent = "I'm fine, really.\n\n" + social.note("I'm fine, really.", turns(("user", "My dog died.")))
    assert strip_hints(sent) == "I'm fine, really."


def test_nobody_is_called_echo_and_neither_owner_nor_loved_one_is_ever_called_dad():
    for who in ("owner", "loved_one", "unknown", None):
        assert stream("That sounds wonderful, echo. I'd love that.", block_names=social.blocked_names(who)).strip() == "That sounds wonderful. I'd love that."
    assert stream("Sounds good, the owner. Soup it is.", block_names=social.blocked_names("loved_one")).strip() == "Sounds good. Soup it is."
    assert stream("Sounds good, the owner.", block_names=social.blocked_names("owner")).strip() == "Sounds good."   # 2026-11-24: measured, eval_social.py -- "I can try, the owner"
    assert "Echo project" in stream("Remember the Echo project.", block_names=social.blocked_names("owner"))
