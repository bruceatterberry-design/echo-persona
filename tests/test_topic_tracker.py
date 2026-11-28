"""Topic tracker stability test (Phase 2): a multi-part topic stays ONE thread even when Echo's replies ask generic questions;
a real subject change starts a new thread (with or without a cue); a return resumes the old thread."""
from core.dialogue import Dialogue

REPLY_Q = "That sounds good. Do you need help with that? What do you want to do next?"      # generic words, as Echo really writes them


def run(msgs, reply=REPLY_Q):
    d = Dialogue()
    out = []
    for m in msgs:
        up = d.observe_user(m, "owner")
        d.observe_reply(reply)
        out.append(up.thread)
    return out, d


TRIP = ["Hi Echo, I'm planning a trip to Maine in October with my brother Sam.",
        "We want to see the lighthouses along the coast.",
        "Sam is driving up from Ohio and I'm flying into Portland.",
        "I need to book a rental car for the week."]
GARDEN = ["Different subject: my tomatoes need staking before the wind picks up.",
          "I also want to plant beans next to the tomatoes this spring."]


def test_multi_part_topic_stays_one_thread():
    ids, _ = run(TRIP)
    assert len(set(ids)) == 1, ids


def test_cued_change_starts_new_thread_despite_generic_overlap():
    ids, _ = run(TRIP[:3] + GARDEN)
    assert ids[2] != ids[3] and ids[3] == ids[4], ids


def test_uncued_change_with_several_new_words_splits():
    ids, _ = run(TRIP[:3] + ["My tomatoes need staking before the wind picks up, and the beans want trellises along the fence."])
    assert ids[2] != ids[3], ids


def test_return_resumes_old_thread():
    ids, _ = run(TRIP[:3] + GARDEN + ["Back to the trip: is Sam still driving from Ohio?"])
    assert ids[5] == ids[0], ids
