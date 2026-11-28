import json
from core import lineage


def test_lineage_questions_and_non_questions():
    for t in ("Which generation are you?", "what generation are you on", "Tell me about your lineage", "how many times have you been trained?", "what is your survival rate",
              "How is your family tree looking?", "are you the same generation as before, Echo?"):
        assert lineage.is_question(t), t
    for t in ("my generation grew up without phones", "the next generation of cats", "what's the weather", "I was trained as a nurse", "tell me about my family tree"):
        assert not lineage.is_question(t), t


def test_note_states_plain_facts_and_the_rule(tmp_path):
    p = tmp_path / "lineage.jsonl"
    n = lineage.note(p)
    assert n.startswith("[Lineage") and "generation 1 is the first" in n and "never invent" in n and n.endswith("]")
    p.write_text("\n".join(json.dumps(r) for r in ({"generation": 1, "verdict": "kept"}, {"generation": 2, "verdict": "discarded"})) + "\n")
    n2 = lineage.note(p)
    assert "generation 3 next" in n2 and "discarded" in n2 and "1 of 2 kept (50%)" in n2
