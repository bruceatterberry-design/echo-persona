"""EDIM (core/dialogue.py), isolated: the spec's Tests 1–10 plus planner, privacy and recovery checks."""
import json
import socket
import time

import pytest

from core import dialogue as dlg
from core.dialogue import Dialogue
from core.state import CognitiveState


class Clock:
    def __init__(self, t=1_762_700_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def tick(self, s=5.0):
        self.t += s


def talk(d, script, clock=None):
    ups = []
    for who, text in script:
        if clock:
            clock.tick()
        if who == "echo":
            d.observe_reply(text)
        else:
            ups.append(d.observe_user(text, who))
    return ups


def topic(d, up):
    return d.thread(up.thread)


# ---- Test 1: basic continuity ----
def test_1_continuity():
    d = Dialogue()
    a, b = talk(d, [("owner", "I'm working on Echo."), ("echo", "That sounds fun."),
                    ("owner", "I want it to become more conversational.")])
    assert a.thread == b.thread
    assert b.ref and b.ref["thing"] == "Echo"


# ---- Test 2: topic interruption and return ----
def test_2_interruption_and_return():
    d = Dialogue()
    first, side, back = talk(d, [("owner", "My computer is overheating."), ("echo", "When does that happen?"),
                                 ("owner", "By the way, what time is it?"), ("echo", "It's 3:15."),
                                 ("owner", "It happens mostly when gaming.")])
    assert side.thread != first.thread
    assert back.thread == first.thread
    assert ["suspended", "active", "topic_return"] in [t[1:] for t in back.transitions]
    assert back.plan["action"] == "RESUME_THREAD"
    q = [q for q in d.d["questions"] if q["asked_by"] == "echo" and "happen" in q["text"]][0]
    assert q["state"] == "answered"


def test_2b_spec_thread_with_those_temperatures():
    d = Dialogue()
    ups = talk(d, [("owner", "My computer keeps freezing when I play games."), ("echo", "Does it happen with every game?"),
                   ("owner", "Mostly the demanding ones."), ("echo", "Have you checked your CPU and GPU temperatures?"),
                   ("owner", "What should I cook for dinner tonight?"), ("echo", "How about pasta?"),
                   ("owner", "Sounds good."), ("owner", "I checked those temperatures.")])
    assert ups[2].thread != ups[0].thread                     # dinner is its own topic
    assert ups[3].plan["action"] == "ACKNOWLEDGE"            # "Sounds good." needs no question
    assert ups[-1].thread == ups[0].thread                   # back to the computer
    assert ups[-1].plan["action"] == "RESUME_THREAD"
    assert "temperatures" in ups[-1].plan["note"]             # still-open question named in the note


# ---- Test 3: reference resolution ----
def test_3_reference():
    d = Dialogue()
    a, b = talk(d, [("owner", "I installed a new GPU."), ("echo", "Nice upgrade."), ("owner", "It seems to run cooler.")])
    assert b.ref["thing"] == "GPU" and b.thread == a.thread and not b.ambiguous


# ---- Test 4: correction ----
def test_4_correction_supersedes_with_provenance():
    d = Dialogue()
    talk(d, [("owner", "The machine has 16 GB RAM."), ("echo", "Good to know."), ("owner", "Sorry, I meant 32 GB.")])
    old, new = d.d["facts"]
    assert old["status"] == "superseded" and old["superseded_by"] == new["id"]
    assert new["text"] == "The machine has 32 GB RAM." and new["supersedes"] == old["id"]
    assert new["speaker"] == "owner" and old["text"] == "The machine has 16 GB RAM."   # history kept
    assert d.d["last_action"] == "RESPOND"


# ---- Test 5: two speakers ----
def test_5_speakers():
    d = Dialogue()
    b1, l1, b2 = talk(d, [("owner", "I'm fixing the trellis this weekend."),
                          ("loved_one", "I have parent conferences on Thursday."), ("owner", "It needs new screws.")])
    assert l1.thread != b1.thread and b2.thread == b1.thread
    assert b2.ref["thing"] == "trellis"
    who = {f["text"]: f["speaker"] for f in d.d["facts"]}
    assert who["I have parent conferences on Thursday."] == "loved_one"
    assert who["I'm fixing the trellis this weekend."] == "owner" and who["It needs new screws."] == "owner"
    assert d.thread(l1.thread)["speaker"] == "loved_one"


# ---- Test 6: uncertainty ----
def test_6_ambiguous_reference_asks():
    d = Dialogue()
    _, b = talk(d, [("owner", "I got a new keyboard and a new mouse today."), ("echo", "Nice!"),
                    ("owner", "It keeps disconnecting.")])
    assert b.ref is None and set(b.ambiguous) == {"keyboard", "mouse"}
    assert b.plan["action"] == "ASK_CLARIFICATION" and "keyboard" in b.plan["note"]


def test_6b_sarcasm_is_uncertain():
    d = Dialogue()
    up = d.observe_user("Well, that worked out great.", "owner")
    hum = [i for i in up.intents if i["type"] == "humor"]
    assert hum and hum[0]["conf"] < 0.5 and "sarcastic" in up.plan["note"]


# ---- Test 7: completion ----
def test_7_completed_not_reopened_without_cue():
    d = Dialogue()
    ups = talk(d, [("owner", "My printer won't print."), ("echo", "Is it showing an error?"),
                   ("owner", "It says paper jam."), ("echo", "Try opening the back tray?"),
                   ("owner", "Okay, that fixed it, it's printing now."), ("echo", "Great!"),
                   ("owner", "Thanks!"), ("owner", "The printer is in the office.")])
    printer = d.thread(ups[0].thread)
    assert printer["state"] == "completed"
    assert ups[2].plan["action"] == "ACKNOWLEDGE" and ups[3].plan["action"] == "ACKNOWLEDGE"
    assert ups[-1].thread != printer["id"] and printer["state"] == "completed"
    again = d.observe_user("The printer jammed again.", "owner")
    assert again.thread == printer["id"] and printer["state"] == "active"
    assert again.plan["action"] == "RESUME_THREAD"


def test_7b_time_alone_never_closes():
    c = Clock()
    d = Dialogue(clock=c)
    up = d.observe_user("My computer keeps freezing in games.", "owner")
    c.tick(3 * 86400)
    d.observe_user("the loved one's school play is Friday.", "loved_one")
    assert d.thread(up.thread)["state"] == "suspended"


def test_dropped_topic_is_abandoned():
    d = Dialogue()
    up = d.observe_user("My computer keeps freezing in games.", "owner")
    d.observe_user("Forget it, let's not talk about that.", "owner")
    assert d.thread(up.thread)["state"] == "abandoned"


# ---- Test 8: persistence across a restart ----
def test_8_restart_restores(tmp_path):
    st = CognitiveState(tmp_path / "state.json")
    d = Dialogue()
    talk(d, [("owner", "My computer is overheating."), ("echo", "When does that happen?")])
    dlg.save(st, d)
    st2 = CognitiveState(tmp_path / "state.json")          # a fresh process reading the file
    d2 = dlg.load(st2)
    assert d2.to_dict() == json.loads(json.dumps(d.to_dict()))
    up = d2.observe_user("It happens mostly when gaming.", "owner")
    assert up.thread == d.active()["id"] and not d2.problems
    ids = [x["id"] for k in ("threads", "facts", "questions") for x in d2.d[k]]
    assert len(ids) == len(set(ids))                        # no duplicated ids after restore


def test_8b_corrupt_state_never_blocks(tmp_path):
    bad = {"v": 1, "threads": [{"id": "t1"}, "junk"], "facts": [{"oops": 1}], "turn": "x"}
    d = Dialogue(bad)
    assert d.d["threads"] == [] and d.problems
    assert d.observe_user("Hello there, how are you?", "loved_one").plan["action"]
    assert Dialogue({"v": 99}).problems == ["reset: ValueError"]
    assert Dialogue("garbage").d["turn"] == 0


# ---- Test 9: long conversation (bounded, fast) ----
def test_9_long_conversation_bounded():
    c = Clock()
    d = Dialogue(clock=c)
    topics = ["My computer keeps freezing in games.", "The garden tomatoes are ripening early.",
              "Milo knocked the plant off the shelf.", "I'm planning a trip to Branson in May.",
              "The truck needs new brake pads."]
    ms = []
    for i in range(120):
        c.tick(20)
        up = d.observe_user(topics[i % 5] if i % 3 == 0 else f"Number {i} detail about item{i % 7} and part{i}.",
                            "owner" if i % 4 else "loved_one")
        d.observe_reply("Interesting, tell me more?" if i % 2 else "Okay.")
        ms.append(up.ms)
    for k, cap in dlg.CAPS.items():
        if k in ("threads", "facts", "questions", "refs"):
            assert len(d.d[k]) <= cap
    assert len(json.dumps(d.to_dict())) < 64_000
    assert sorted(ms)[int(len(ms) * 0.95)] < 5.0


# ---- Test 10: no tower, no network ----
def test_10_no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("EDIM must not use the network")
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    d = Dialogue()
    talk(d, [("owner", "My computer is overheating."), ("echo", "When does that happen?"),
             ("owner", "Mostly when gaming.")])
    assert d.active()


# ---- planner, privacy ----
def test_planner_does_not_force_questions():
    d = Dialogue()
    ups = talk(d, [("owner", "I finally fixed the trellis."), ("echo", "How did it go?"),
                   ("owner", "It went well, took two hours."), ("echo", "Did you use new screws?"),
                   ("owner", "Yes, brass ones from the hardware store.")])
    assert ups[-1].plan["action"] == "ACKNOWLEDGE" and "without asking" in ups[-1].plan["note"]


def test_closing():
    assert Dialogue().observe_user("Okay, that's all.", "owner").plan["action"] == "CLOSE_CONVERSATION"


def test_record_has_no_conversation_words():
    d = Dialogue()
    up = d.observe_user("I installed a new GPU from Micro Center.", "owner")
    d.observe_reply("Nice!")
    up = d.observe_user("It seems to run cooler.", "owner")
    rec = json.dumps(up.record())
    for w in ("GPU", "Micro", "cooler", "installed"):
        assert w not in rec


def test_session_end_suspends_and_cleans():
    c = Clock()
    d = Dialogue(clock=c)
    up = d.observe_user("My computer is overheating.", "owner")
    c.tick(dlg.SESSION_GAP_S + 1)
    d.observe_user("Good morning, how are the cats?", "loved_one")
    assert d.thread(up.thread)["state"] == "suspended"
    c.tick(dlg.KEEP_S + 10)
    d.end_session()
    assert d.d["facts"] == [] and all(t["id"] != up.thread for t in d.d["threads"])


def test_question_about_something_said_earlier():
    d = Dialogue()
    talk(d, [("owner", "The tower has 16 GB of RAM."), ("echo", "Nice."), ("owner", "Sorry, I meant 32 GB."),
             ("echo", "Got it.")])
    up = d.observe_user("How much RAM does the tower have?", "owner")
    assert up.plan["why"] == "answer_said_earlier"
    assert "32 GB" in up.plan["note"] and "corrected from" in up.plan["note"]
    up2 = Dialogue().observe_user("How much RAM does the tower have?", "owner")
    assert up2.plan["why"] == "question_or_request"          # nothing said earlier: no note


# ---- Echo's own curiosity question: only at a real pause ----
def test_curiosity_held_after_feelings_and_open_topics():
    d = Dialogue()
    up = d.observe_user("I'm really sad today.", "owner")
    assert d.may_ask_own(up) == (False, "emotional_disclosure")
    d.observe_reply("I'm sorry, the owner.")
    up = d.observe_user("It's fine.", "owner")
    assert d.may_ask_own(up) == (False, "recent_feelings")

    d = Dialogue()
    d.observe_user("My printer won't print.", "owner")
    d.observe_reply("Is it showing an error?")
    up = d.observe_user("Not sure.", "owner")
    assert d.may_ask_own(up)[0] is False                     # Echo just asked / topic still open

    d = Dialogue()
    for t in ("The garden looks good this year.", "The tomatoes are tall now.", "We had rain last night."):
        up = d.observe_user(t, "owner")
        d.observe_reply("That's lovely.")
    up = d.observe_user("Okay.", "owner")
    assert d.may_ask_own(up) == (True, "pause")             # a real lull: the question may come


def test_curiosity_held_when_echo_asked_two_of_last_three():
    d = Dialogue()
    for t, r in (("We went to Branson last spring.", "Will you tell me more?"), ("We loved it.", "What did we do?"),
                 ("The shows were great.", "That sounds relaxing.")):
        d.observe_user(t, "owner")
        d.observe_reply(r)
    up = d.observe_user("The food was good too.", "owner")
    assert d.may_ask_own(up) == (False, "echo_asked_recently")


def test_curiosity_held_when_echo_asked_two_replies_ago():   # master prompt 2026-11-10: "in your last two replies"
    d = Dialogue()
    for t, r in (("The garden looks good this year.", "That's lovely."), ("The tomatoes are tall now.", "Did you stake them?"),
                 ("We had rain last night.", "That will help them.")):
        d.observe_user(t, "owner")
        d.observe_reply(r)
    up = d.observe_user("Okay.", "owner")
    assert d.may_ask_own(up) == (False, "echo_asked_recently")


def test_ambiguous_but_unresolved_reference_asks_only_on_a_request():
    """2026-11-24 (the owner, measured): "Can you open it for me?" out of the blue used to come back the same as a
    message with no "it" at all, so the model just guessed (opened a website, unasked). Now it asks -- but only
    when the referent is something Echo would need to act on; idiomatic "it"/"that" with nothing to do about it
    ("that's fine", "that worked out great") must not suddenly demand clarification."""
    assert Dialogue().observe_user("Can you open it for me?", "owner").plan == {
        "action": "ASK_CLARIFICATION", "why": "nothing_to_resolve",
        "note": "[Conversation note: they said \"it\"/\"that\"/\"this\", but nothing was named recently that it "
                "could mean. I ask what they mean, briefly, instead of guessing.]"}
    for text in ("It's fine.", "Well, that worked out great.", "That sounds good."):
        up = Dialogue().observe_user(text, "owner")
        assert up.plan["action"] != "ASK_CLARIFICATION", (text, up.plan)


def test_unresolved_reference_does_not_inflate_the_ambiguous_count():
    up = Dialogue().observe_user("Can you open it for me?", "owner")
    assert up.record()["ambiguous"] == 0   # it's a sentinel (nothing to choose between), not a real candidate count


def test_plain_thanks_gets_a_short_reply_note_not_silence():
    """2026-11-24 (the owner, measured, reproduced live): a plain "Thanks, that's helpful" used to get no guidance at
    all, and the model sometimes took that as agreeing to an earlier open-ended offer, launching into a full
    unprompted re-explanation. Now it gets an explicit nudge to keep it short and not reopen anything unasked."""
    up = Dialogue().observe_user("Thanks, that's helpful.", "owner")
    assert up.plan["action"] == "ACKNOWLEDGE" and up.plan["why"] == "short_reply"
    assert "short" in up.plan["note"] and "unprompted" in up.plan["note"]


def test_thanks_after_two_unrelated_detours_does_not_reopen_the_old_thread():
    """2026-11-24 (the owner, measured, reproduced live, full scenario): retirement -> car engine -> math -> "Thanks,
    that's helpful." The referential "that" in a plain thank-you used to resolve back to whatever was just
    discussed and, with the reference-target scoring bonus, was often enough on its own to trigger a full
    RESUME_THREAD -- reopening and re-explaining an earlier topic nobody asked to continue."""
    d = Dialogue()
    d.observe_user("I've been thinking about whether I should retire next year.", "owner")
    d.observe_reply("Retirement is a big decision. Would you like to talk more about what's on your mind?")
    d.observe_user("Explain in detail how a car engine works.", "owner")
    d.observe_reply("A car engine works by... Want me to go into more detail on any specific part?")
    d.observe_user("What's 12 times 13?", "owner")
    d.observe_reply("12 times 13 is 156. Let me know if you'd like to see how that works step by step!")
    up = d.observe_user("Thanks, that's helpful.", "owner")
    assert up.plan["action"] == "ACKNOWLEDGE" and up.plan["why"] == "short_reply"


def test_unrelated_question_does_not_stay_glued_to_an_open_thread():
    """2026-11-24 (the owner, measured, reproduced live): an unrelated factual question used to stay attached to
    whatever thread Echo had last asked an open question in, on the theory it might be answering it -- so "explain
    how a car engine works" stayed in the "retirement" thread after Echo asked "what's on your mind?", and later,
    the old open question surfaced ("Still open: ...") in the middle of an unrelated reply. Now a new thread forms
    unless the new message actually relates to what Echo asked, not just to the thread in general."""
    d = Dialogue()
    d.observe_user("I've been thinking about whether I should retire next year.", "owner")
    d.observe_reply("That's a big decision. Would you like to talk more about what's on your mind?")
    up = d.observe_user("Explain in detail how a car engine works.", "owner")
    threads = {t["id"]: t for t in d.d["threads"]}
    assert threads[up.thread]["state"] == "active" and "engin" in threads[up.thread]["label"]   # stemmed
    retirement = next(t for tid, t in threads.items() if tid != up.thread)
    assert retirement["state"] == "suspended"
    assert d._open_questions(retirement["id"], "echo")   # still open -- not silently marked answered by the detour

    # a reply that DOES relate to Echo's open question still stays in that thread, exactly as before
    d2 = Dialogue()
    d2.observe_user("I've been thinking about whether I should retire next year.", "owner")
    d2.observe_reply("That's a big decision. What's making you consider it now?")
    up2 = d2.observe_user("Mostly the commute, it's getting old.", "owner")
    assert len(d2.d["threads"]) == 1 and up2.thread == d2.d["threads"][0]["id"]   # no new thread: relates to what Echo asked


def test_no_question_of_echos_own_right_after_a_thanks_but_a_plain_pause_still_allows_one():
    d = Dialogue()
    for t in ("The garden looks good this year.", "The tomatoes are tall now.", "We had rain last night."):
        d.observe_user(t, "owner")
        d.observe_reply("That's lovely.")
    for thanks in ("Thanks, that helped.", "Thank you!", "thx", "Much appreciated."):
        d2 = Dialogue()
        for t in ("The garden looks good this year.", "The tomatoes are tall now.", "We had rain last night."):
            d2.observe_user(t, "owner")
            d2.observe_reply("That's lovely.")
        up = d2.observe_user(thanks, "owner")
        assert d2.may_ask_own(up) == (False, "thanks"), thanks
    up = d.observe_user("Okay.", "owner")
    assert d.may_ask_own(up) == (True, "pause")             # not a thanks: the existing lull rule is unchanged
