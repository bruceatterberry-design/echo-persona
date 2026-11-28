"""Goals that last (core/goals.py): rules, retention, the consumer. Deterministic clock, no model."""
import time

import pytest

from core.goals import DAY, Goals, due_from, extract, keys

T0 = time.mktime((2026, 11, 11, 9, 0, 0, 0, 0, -1))   # a Wednesday morning


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t

    def adv(self, s):
        self.t += s


@pytest.fixture
def g(tmp_path):
    c = Clock()
    book = Goals(tmp_path / "goals.sqlite", clock=c)
    book.c = c
    return book


def kinds(text):
    return [(k, ph) for k, ph, _d, _r in extract(text, T0)]


def test_waiting_found():
    assert kinds("My test results come back tomorrow.")[0][0] == "waiting"
    assert kinds("The vet appointment is on Friday and I'm nervous.")[0][0] == "waiting"
    assert kinds("I'm waiting to hear about the loan.")[0][0] == "waiting"


def test_project_found():
    assert kinds("I'm sanding the fence boards this week.")[0][0] == "project"
    assert kinds("We need to replace the porch light before winter.")[0][0] == "project"


def test_not_goals():
    for s in ["What time is my appointment tomorrow?", "If I fix the fence, we could paint it.", "I'm not working on the fence anymore.",
              "The fence is done.", "Thanks, that helped.", "I got the job!", "The cats were chasing each other this morning."]:
        assert kinds(s) == [], s


def test_phrase_is_short_and_theirs():
    k = kinds("I'm refinishing the old oak table that my grandfather built in the garage back in nineteen seventy and I love it so much")
    assert k and len(k[0][1]) <= 80


def test_due_dates():
    assert due_from("tomorrow", T0) == T0 - 9 * 3600 + 2 * DAY
    assert due_from("on Friday", T0) > due_from("tomorrow", T0)
    assert due_from("nothing here", T0) is None


def test_observe_adds_once_and_dedupes(g):
    r = g.observe("My test results come back tomorrow.", "owner")
    assert len(r["added"]) == 1
    assert g.observe("The test results are coming tomorrow, I think.", "owner")["added"] == []
    assert g.snapshot()["waiting"] == 1


def test_close_by_saying_done(g):
    g.observe("I'm sanding the fence boards.", "owner")
    g.c.adv(DAY)
    r = g.observe("Finally finished sanding the fence.", "owner")
    assert r["closed"] and g.open() == []


def test_mention_resets_quiet(g):
    g.observe("I'm sanding the fence boards.", "owner")
    g.c.adv(2 * DAY)
    g.observe("The fence needs another coat.", "owner")
    assert g.pick("owner") is None   # just talked about it: not now


def test_project_followup_after_quiet_day_forward(g):
    g.observe("I'm sanding the fence boards.", "owner")
    assert g.pick("owner") is None            # too fresh
    g.c.adv(DAY + 3600)
    p = g.pick("owner")
    assert p and p.kind == "project" and "suggestion" in g.line(p) and "yesterday" in g.line(p)


def test_waiting_followup_when_due_passed(g):
    g.observe("My test results come back tomorrow.", "owner")
    g.c.adv(DAY)
    assert g.pick("owner") is None            # not due yet (tomorrow midnight+)
    g.c.adv(DAY)
    p = g.pick("owner")
    assert p and p.kind == "waiting" and "how it turned out" in g.line(p) and "days ago" in g.line(p)


def test_only_the_right_person_hears_it(g):
    g.observe("My test results come back tomorrow.", "owner")
    g.c.adv(3 * DAY)
    assert g.pick("loved_one") is None and g.pick("unknown") is None and g.pick(None) is None   # the owner's goal is not for others
    assert g.pick("owner")


def test_unattributed_goes_to_unattributed(g):
    g.observe("My test results come back tomorrow.", None)       # typed, no voice check
    g.c.adv(3 * DAY)
    assert g.pick("loved_one") is None and g.pick("owner") is None
    assert g.pick(None) and g.pick("unknown")


def test_once_a_day_and_one_per_session(g):
    g.observe("My test results come back tomorrow.", "owner")
    g.observe("I'm sanding the fence boards.", "owner")
    g.c.adv(3 * DAY)
    a = g.pick("owner")
    g.mark_prompted(a.id)
    assert g.pick("owner") is None            # one per session even though another is open
    g.c.adv(3 * 3600)
    b = g.pick("owner")
    assert b and b.id != a.id                 # the other one now
    g.mark_prompted(b.id)
    g.c.adv(3 * 3600)
    assert g.pick("owner") is None            # both raised within the day
    g.c.adv(DAY)
    assert g.pick("owner")


def test_awareness_spotlight_is_preferred(g):
    g.observe("My test results come back tomorrow.", "owner")
    g.observe("I'm sanding the fence boards.", "owner")
    g.c.adv(5 * DAY)
    ids = {x.kind: x.id for x in g.open()}
    assert g.pick("owner", focus=[f"goal:{ids['project']}"]).kind == "project"


def test_retention(g):
    g.observe("I'm sanding the fence boards.", "owner")
    g.c.adv(31 * DAY)
    g.expire()
    assert g.open() == [] and g.all()[0].status == "dropped"
    g.c.adv(31 * DAY)
    g.expire()
    assert g.all() == []


def test_page_actions(g):
    gid = g.add("project", "owner", "paint the shed")
    assert g.close(gid) and not g.close(gid)
    assert g.delete(gid) and g.get(gid) is None


def test_bids_shape(g):
    g.observe("My test results come back tomorrow.", "owner")
    b = g.bids()[0]
    assert b.ref.startswith("goal:") and b.source == "goals" and 0 <= b.salience <= 1 and b.expires > g.c()


def test_cap(g):
    for i in range(60):
        g.add("project", "owner", f"thing number {i} alpha{i}")
    g.observe("I'm painting the shed.", "owner")
    assert len(g.open()) <= 61


def test_keys():
    assert "fence" in keys("sanding the fence boards") and "the" not in keys("the fence")


def test_not_finished_stays_open(g):
    g.observe("I'm sanding the fence boards.", "owner")
    r = g.observe("I haven't finished sanding the fence yet.", "owner")
    assert r["closed"] == [] and len(g.open()) == 1


def test_claude_turns_are_not_goals():
    from core.goals import from_claude
    assert from_claude("(This is Claude, your big brother, speaking, not the owner.) I'm running a few tests today.")
    assert not from_claude("(This is the owner, the owner, speaking.) I'm running a few tests today.")
    assert not from_claude("This is Claude Monet's garden")
