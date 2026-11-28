from core import docstyle as s

ANSWER = ("Here is your data sheet:\n\n| Date | Trial | Prompt Level | Notes |\n|---|---|---|---|\n| | 1 | | |\n| | 2 | | |\n\n"
          "**Scoring key**\nI = independent, V = verbal prompt, P = physical prompt. " * 3)


def test_learns_layouts_from_chatgpt_history(tmp_path):
    f = tmp_path / "style.json"
    pairs = [("1", "Can you make a data sheet for matching colors", ANSWER), ("2", "what is the capital of France", "Paris is it. " * 30)]
    assert s.learn(pairs, f) == 1                                             # only the document request counts
    assert s.table_headers(ANSWER) == ["Date", "Trial", "Prompt Level", "Notes"]
    note = s.prompt_note("sheet", f)
    assert "prompt level" in note.lower() and "the loved one's preferences" in note
    assert s.prompt_note("doc", f) == "" or "Section headings" in s.prompt_note("doc", f) or "example" in s.prompt_note("doc", f)


def test_feedback_becomes_defaults(tmp_path):
    f = tmp_path / "style.json"
    assert s.prompt_note("sheet", f) == ""                                    # nothing learned yet: no note
    s.note_feedback("sheet", "changed", "add a column for notes", f)
    s.note_feedback("sheet", "approved", "", f)
    assert "add a column for notes" in s.prompt_note("sheet", f)
    for _ in range(4):
        s.note_feedback("sheet", "disapproved", "", f)
    assert "more complete" in s.prompt_note("sheet", f)


def test_standing_rules_and_liked_example(tmp_path):
    f = tmp_path / "style.json"
    assert s.rule_from("Echo, always put a notes column on my data sheets") and not s.rule_from("what is the capital of Ohio")
    assert not s.rule_from("I like pizza and ice cream a lot") and not s.rule_from("do you always put a notes column?")
    s.add_rule("always put a notes column on my data sheets", f)
    s.note_feedback("sheet", "approved", excerpt="Date,Trial,Notes\n1,2,3", path=f)
    note = s.prompt_note("sheet", f)
    assert "always put a notes column" in note and "last data sheet she approved" in note
    s.note_feedback("sheet", "changed", "make it shorter just for today", f, remember=False)
    assert "shorter" not in s.prompt_note("sheet", f)                     # a one-off change is not kept as a habit
    assert s.summary(f)["rules"] and s.summary(f)["liked_kinds"] == ["sheet"]
