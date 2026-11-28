"""Echo's own phone calls, run against a fake phone line: the owner's rules, in order."""
from __future__ import annotations

import time
from contextlib import contextmanager

import numpy as np

from echolink.callagent import CallAgent, closing_line, opening


class Line:
    """What the other person says, one item per time Echo listens (None = silence)."""
    def __init__(self, said):
        self.said, self.now = list(said), ""


class FakeAudio:
    def __init__(self, line):
        self.line, self.muted, self.spoken = line, False, 0

    def start(self): pass
    def stop(self): pass
    def drain(self): pass

    def listen(self, wait_s, quiet_s=1.3, max_s=25, cancelled=lambda: False):
        x = self.line.said.pop(0) if self.line.said else None
        if x is None:
            return None
        self.line.now = x
        return np.ones(16000, dtype=np.float32)

    def speak(self, pcm, rate):
        self.spoken += 1

    def feed(self, pcm, rate): self.spoken += 1
    def flush(self): pass
    def wait_drained(self, cancelled=lambda: False): pass
    def hush(self): pass


class FakeResp:
    def __init__(self, j=None):
        self.j, self.status_code, self.headers = j, 200, {"X-Sample-Rate": "24000"}
    def json(self): return self.j
    def iter_raw(self): yield b"\0\0" * 24000


class FakeHttp:
    def __init__(self, line): self.line = line
    def post(self, url, **kw): return FakeResp({"text": self.line.now})

    @contextmanager
    def stream(self, *a, **kw): yield FakeResp()


class FakePhone:
    def __init__(self): self.log = []
    def route(self): self.log.append("route")
    def unroute(self): self.log.append("unroute")
    def dial(self, n): self.log.append("dial " + n)
    def hang_up(self): self.log.append("hang_up"); return True


class FakeBrain:
    """Follows the rules the real prompt asks for, so the call's flow can be checked."""
    def plan(self, name, request):
        return {"business": "to introduce myself", "question": "What do you think of the owner having an AI assistant?",
                "goal": "say hello", "opening": opening(name, "to introduce myself",
                                                         "What do you think of the owner having an AI assistant?")}

    def words(self, call, task):
        yield {"answer": "Good question. I'm the owner's assistant on his Mac.", "ack": "That's great to hear.",
               "answer_ack": "I live on the owner's Mac."}[task]

    def summary(self, call): return "Riley answered and liked it."


def run(said, tmp_path):
    line = Line(said)
    phone = FakePhone()
    a = CallAgent(tmp_path, brain=FakeBrain(), audio_factory=lambda: FakeAudio(line), phone=phone, http=FakeHttp(line))
    c = a.plan("Riley Ortiz", "+15555550100", "call Riley and introduce yourself")
    a.start(c.id)
    for _ in range(400):
        if c.state == "ended":
            break
        time.sleep(0.02)
    return c, phone


def test_opening_follows_owners_words():
    assert opening("Riley Ortiz", "to introduce myself", "What do you think") == \
        "Hello Riley, this is Echo. the owner wanted me to call you to introduce myself. What do you think?"
    assert opening("the loved one", "the dinner plans", "Is six okay?").startswith("Hello the loved one, this is Echo. the owner wanted me to call you about the dinner plans.")


def test_answer_question_close_wait_for_goodbye_then_hang_up(tmp_path):
    c, phone = run(["Hello?", "Ha, that's pretty cool, I like it.", "Okay, bye Echo!"], tmp_path)
    who = [x["who"] for x in c.lines]
    assert who == ["Riley", "echo", "Riley", "echo", "Riley"]
    assert c.lines[1]["text"].startswith("Hello Riley, this is Echo. the owner wanted me to call you")
    assert c.lines[3]["text"].endswith("Thank you for your time, Riley. Talk to you soon.")
    assert phone.log[0] == "route" and phone.log[1] == "dial +15555550100" and phone.log[-2:] == ["hang_up", "unroute"]
    assert c.summary and (tmp_path / "owner" / "notes.jsonl").read_text().count("Echo called Riley Ortiz") == 1


def test_follow_up_question_after_goodbye_keeps_talking(tmp_path):
    c, _ = run(["Hello?", "Sounds good.", "Wait, where do you live?", "Oh nice. Bye!"], tmp_path)
    echo = [x["text"] for x in c.lines if x["who"] == "echo"]
    # answer → goodbye; follow-up question → answered + goodbye again; their "bye" → hang up
    assert echo[1].endswith(closing_line("Riley Ortiz")) and echo[2].startswith("I live on the owner's Mac.")
    assert echo[2].endswith(closing_line("Riley Ortiz")) and len(echo) == 3 and c.lines[-1]["who"] == "Riley"


def test_no_answer_and_voicemail(tmp_path):
    c, phone = run([None], tmp_path)
    assert c.lines == [] or c.lines[-1]["text"] == "No answer."
    assert "hang_up" in phone.log
    c2, _ = run(["Hi, you've reached Riley, leave a message after the tone.", None], tmp_path)
    assert "He'll try you again soon" in c2.lines[-1]["text"]


def test_only_one_call_and_never_twice(tmp_path):
    line = Line(["Hello?"] + [None] * 5)
    a = CallAgent(tmp_path, brain=FakeBrain(), audio_factory=lambda: FakeAudio(line), phone=FakePhone(), http=FakeHttp(line))
    c = a.plan("Riley Ortiz", "+15555550100", "x")
    a.start(c.id)
    import pytest
    with pytest.raises(RuntimeError):
        a.start(c.id)


def test_reaction_rules():
    from echolink.callagent import reaction
    assert reaction("Ha, that's pretty cool.", closed=False) == "ack_close"
    assert reaction("Where do you live?", closed=False) == "answer"
    assert reaction("Okay, talk soon!", closed=False) == "close"
    assert reaction("Okay, bye!", closed=True) == "hang_up"
    assert reaction("Wait, what time Friday?", closed=True) == "answer_close"
    assert reaction("Sorry, who is this?", closed=False) == "repeat"
    assert reaction("There's no Riley here, you have the wrong number.", closed=False) == "wrong"


def test_greets_whoever_is_called_by_their_proper_name():
    from echolink.callagent import closing_line, opening
    assert opening("the owner's loved one", "to say hi", "How are you").startswith("Hello the loved one, this is Echo.")
    assert opening("Neighbor Katie Beck", "to say hi", "How are you").startswith("Hello Katie, this is Echo.")
    assert opening("Dr. Sam Patel", "about Friday", "Is that okay").startswith("Hello Dr. Patel, this is Echo.")
    assert opening("VZ Roadside Assistance", "about the car", "Can you help").startswith("Hello, this is Echo.")
    assert closing_line("the owner's loved one") == "Thank you for your time, the loved one. Talk to you soon."
    assert closing_line("Apple Inc.") == "Thank you for your time. Talk to you soon."


def test_reaction_bye_phrases_are_not_questions():
    from echolink.callagent import reaction
    assert reaction("Have a good day.", closed=True) == "hang_up"
    assert reaction("Do you need anything else?", closed=True) == "answer_close"


def test_voice_stream_is_continuous_with_reserve_and_refill():
    from echolink.callagent import CallAudio, RATE
    a = CallAudio.__new__(CallAudio)
    a.sd = type("SD", (), {"OutputStream": lambda *x, **k: type("O", (), {"start": lambda s: None,
                                                                           "stop": lambda s: None,
                                                                           "close": lambda s: None})(),
                           "query_devices": staticmethod(lambda: [{"name": "BlackHole 2ch", "max_output_channels": 2,
                                                                   "max_input_channels": 2}])})
    import numpy as np
    tone = (np.sin(np.arange(24000) * 2 * np.pi * 220 / 24000) * 8000).astype("<i2").tobytes()
    a.feed(tone[:4801], 24000)              # odd byte count: the half sample is kept for the next piece
    assert not a.gate                        # 0.1 s: still gathering the 0.5 s reserve
    a.feed(tone[4801:], 24000)
    assert a.gate and abs(a.pending_s() - 1.0) < 0.01     # 1 s of 24 kHz → 48 kHz, nothing lost or doubled
    joined = np.concatenate(a._q)
    assert np.max(np.abs(np.diff(joined))) < 0.02          # no click where the two pieces meet


def test_long_sentences_go_to_the_voice_in_short_phrases():
    from echolink.callagent import phrases
    long = ("They beat the Milwaukee Brewers in the National League Championship Series and then came back from a "
            "three to two deficit against Denver, winning game seven in extra innings on a home run by Freddie Freeman.")
    out = phrases(long)
    assert len(out) >= 3 and all(len(p) <= 90 for p in out) and " ".join(out).split() == long.split()
    assert phrases("Short one.") == ["Short one."]


# ---- the store stock check (Meal Planner, 2026-11-25): the owner's script, word for word ------------------------------------------------
import json as _json


class StockBrain(FakeBrain):
    """A brain whose assess answers come from what the store said."""
    def __init__(self, verdicts): self.verdicts = verdicts
    def ask(self, prompt, schema=None, temperature=0.3):
        return _json.dumps({"items": [{"i": i, "status": s, "note": n} for i, (s, n) in enumerate(self.verdicts)]})


class StockPhone(FakePhone):
    def dtmf(self, d): self.log.append("dtmf " + d); return True


def run_stock(said, tmp_path, verdicts=(("yes", "aisle 12"), ("no", ""))):
    line = Line(said)
    phone = StockPhone()
    a = CallAgent(tmp_path, brain=StockBrain(list(verdicts)), audio_factory=lambda: FakeAudio(line), phone=phone, http=FakeHttp(line))
    c = a.plan_stock("Walmart Riverside #106", "+15555550100", [{"item": "ground beef", "qty": "3 lb"}, {"item": "cornbread mix", "qty": "1 box"}])
    a.start(c.id)
    for _ in range(500):
        if c.state == "ended":
            break
        time.sleep(0.02)
    return c, phone


def test_stock_opening_is_the_exact_words_with_no_name():
    from echolink.callagent import stock_opening
    s = stock_opening([{"item": "ground beef"}, {"item": "cornbread mix"}, {"item": "shrimp"}])
    assert s == "Hello, I would like to know if you have ground beef, cornbread mix and shrimp available at the store."
    assert "Echo" not in s and "the owner" not in s
    assert stock_opening([{"item": "milk"}]) == "Hello, I would like to know if you have milk available at the store."


def test_stock_call_goes_through_a_menu_with_zero_then_asks_thanks_and_hangs_up(tmp_path):
    c, phone = run_stock(["Thank you for calling Walmart. For pharmacy, press 1. For the main menu, press 2.", "Please hold while I transfer your call.",
                          "Hello, Walmart, how can I help you?", "We have ground beef in aisle 12 but we are out of cornbread mix."], tmp_path)
    assert "dtmf 0" in phone.log                                            # a menu: always 0, never any other digit
    assert not any(x.startswith("dtmf") and x != "dtmf 0" for x in phone.log)
    said = [x["text"] for x in c.lines if x["who"] == "echo"]
    assert said[0] == "Hello, I would like to know if you have ground beef and cornbread mix available at the store."   # (after "Sure, thank you." if put on hold)
    assert said[-1] == "Thank you, have a nice day."
    assert phone.log[-2:] == ["hang_up", "unroute"]
    assert all("Echo" not in t and "the owner" not in t for t in said)           # never says its name
    assert [r["status"] for r in c.results] == ["yes", "no"] and c.results[0]["need"] == "3 lb" and c.results[0]["note"] == "aisle 12"
    assert "ground beef: need 3 lb: available (aisle 12)" in c.result_text and "cornbread mix: need 1 box: not available" in c.result_text
    assert c.kind == "stock" and "Called the store about ground beef and cornbread mix." in c.summary


def test_stock_call_answers_honestly_when_asked_who_is_calling(tmp_path):
    c, _ = run_stock(["Walmart, how can I help?", "Who is this? Are you a real person?", "Okay. Yes we have both."], tmp_path, (("yes", ""), ("yes", "")))
    said = [x["text"] for x in c.lines if x["who"] == "echo"]
    assert said[1] == "I'm an automated assistant calling on behalf of a customer."
    assert said[-1] == "Thank you, have a nice day."


def test_stock_call_gives_quantities_only_when_asked(tmp_path):
    c, _ = run_stock(["Hello?", "How many do you need?", "Okay, we have both."], tmp_path, (("yes", ""), ("yes", "")))
    said = [x["text"] for x in c.lines if x["who"] == "echo"]
    assert said[1] == "Here is what I need: 3 lb ground beef; 1 box cornbread mix."
    assert "3 lb" not in said[0]


def test_stock_call_voicemail_leaves_no_message_and_no_answer_is_honest(tmp_path):
    c, phone = run_stock(["You have reached the store voicemail, leave a message after the tone."], tmp_path)
    assert not any(x["who"] == "echo" for x in c.lines) and "hang_up" in phone.log
    assert [r["status"] for r in c.results] == ["unknown", "unknown"]
    c2, _ = run_stock([None], tmp_path)
    assert "Nobody answered" in c2.result_text


def test_stock_plan_needs_items_and_public_view_has_results(tmp_path):
    a = CallAgent(tmp_path, brain=StockBrain([]), audio_factory=lambda: None, phone=StockPhone(), http=None)
    try:
        a.plan_stock("Walmart", "+15555550100", [])
        assert False, "should refuse an empty list"
    except ValueError:
        pass
    c = a.plan_stock("Walmart", "+15555550100", [{"item": "milk", "qty": "1 gal"}])
    p = c.public()
    assert p["items"] == [{"item": "milk", "qty": "1 gal"}] and p["results"][0]["status"] == "unknown" and p["opening"].startswith("Hello, I would like")
