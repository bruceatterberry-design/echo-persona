"""Section 10A.5: candidate evaluation harness. No model is called: runners are fakes."""
import itertools
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_evolve_model_roles import LLAMA, OLLAMA, Q, full  # noqa: F401,E402

CASES = [{"id": f"c{i}", "prompt": f"q{i}", "checks": [{"type": "contains", "value": f"a{i}"}]} for i in range(6)]


@pytest.fixture()
def E(Q):
    full(Q)
    from evolve.models import evaluation
    return evaluation


def runner(correct, fail=(), boom=()):
    def f(model, prompt):
        i = prompt[1:]
        if i in boom:
            raise RuntimeError("x")
        return f"A{i}" if i not in fail and correct else "nope"
    return f


def clock(step):
    c = itertools.count()
    return lambda: next(c) * step / 2     # each case reads the clock twice -> latency == step/ ... deterministic


def test_set_is_immutable_and_versioned(E):
    r1 = E.add_set("s", CASES)
    assert r1["version"] == 1 and E.add_set("s", CASES)["new"] is False
    r2 = E.add_set("s", CASES[:5])
    assert r2["version"] == 2 and E.get_set("s", 1)["hash"] == r1["hash"] != r2["hash"]


def test_cases_need_checks_and_unique_ids(E):
    assert not E.add_set("s", [{"id": "a", "prompt": "p", "checks": []}])["ok"]
    assert not E.add_set("s", [CASES[0], CASES[0]])["ok"]
    assert not E.add_set("s", [{"id": "a", "prompt": "p", "checks": [{"type": "regex", "value": "("}]}])["ok"]


def test_checks_are_deterministic(E):
    case = {"checks": [{"type": "number", "value": 42}, {"type": "not_contains", "value": "sorry"}, {"type": "max_chars", "value": 20}]}
    assert E.check(case, "It is 42.")["passed"]
    assert not E.check(case, "sorry, 41")["passed"]
    assert E.check(case, "x" * 30)["failed"] == ["number:42", "max_chars:20"]


def test_runner_error_is_a_fail_not_a_pass(E):
    E.add_set("s", CASES)
    r = E.run(OLLAMA, "s", runner(True, boom=("0",)))
    assert r["metrics"]["error_rate"] == round(1 / 6, 4) and r["metrics"]["correctness"] == round(5 / 6, 4)


def test_refuses_different_sets(E):
    E.add_set("s", CASES)
    a = E.run(OLLAMA, "s", runner(True))["run"]
    E.add_set("s", CASES[:5])
    b = E.run(LLAMA, "s", runner(True))["run"]
    assert not E.compare(a, b)["ok"]


def test_retired_refused_experimental_flagged(Q, E):
    E.add_set("s", CASES)
    Q.R.set_state(LLAMA, "retired", by="owner", reason="t")
    assert not E.run(LLAMA, "s", runner(True))["ok"]
    Q.R.set_state(LLAMA, "experimental", by="owner", reason="t")
    assert E.run(LLAMA, "s", runner(True))["experimental"] is True


def test_candidate_dominates(E):
    E.add_set("s", CASES)
    a = E.run(OLLAMA, "s", runner(True, fail=("1", "2")))["run"]
    b = E.run(LLAMA, "s", runner(True))["run"]
    r = E.compare(a, b)
    assert r["verdict"] == "candidate_dominates" and r["cases_gained"] == ["c1", "c2"] and r["cases_lost"] == []


def test_trade_off_never_one_number(E):
    E.add_set("s", CASES)
    slow = E.run(OLLAMA, "s", runner(True), clock=clock(4.0))["run"]
    fast = E.run(LLAMA, "s", runner(True, fail=("1", "2")), clock=clock(1.0))["run"]
    r = E.compare(slow, fast)
    assert r["verdict"] == "trade_off" and "latency_s" in r["candidate_better_on"] and "correctness" in r["baseline_better_on"]
    assert "score" not in r and "winner" not in r


def test_insufficient_data(E):
    E.add_set("t", CASES[:3])
    a, b = E.run(OLLAMA, "t", runner(True))["run"], E.run(LLAMA, "t", runner(True))["run"]
    assert E.compare(a, b)["verdict"] == "insufficient_data"
    E.add_set("u", CASES)
    a, b = E.run(OLLAMA, "u", runner(True))["run"], E.run(LLAMA, "u", runner(False, boom=("0", "1")))["run"]
    assert E.compare(a, b)["verdict"] == "insufficient_data"


def test_does_not_promote_or_touch_roles(Q, E):
    E.add_set("s", CASES)
    before = Q.S.table()
    a, b = E.run(OLLAMA, "s", runner(False))["run"], E.run(LLAMA, "s", runner(True))["run"]
    E.compare(a, b)
    assert Q.S.table() == before and Q.S.rows(basis="proposed") == []


def test_source_calls_no_model():
    src = (Path(__file__).resolve().parents[1] / "evolve/models/evaluation.py").read_text()
    for bad in ("httpx", "requests", "subprocess", "/api/generate", "roles"):
        assert bad not in src.replace("`roles`", "")


def test_error_fails_even_when_empty_output_would_pass_checks(E):
    E.add_set("n", [{"id": f"n{i}", "prompt": f"q{i}", "checks": [{"type": "not_contains", "value": "zzz"}]} for i in range(6)])
    assert E.run(OLLAMA, "n", runner(True, boom=("0",)))["metrics"]["correctness"] == round(5 / 6, 4)


def test_lost_case_blocks_domination(E):
    E.add_set("s", CASES)
    base = E.run(OLLAMA, "s", runner(True, fail=("1", "2")))["run"]

    def cand(model, prompt):
        return "nope" if prompt == "q0" else f"A{prompt[1:]}"
    r = E.compare(base, E.run(LLAMA, "s", cand)["run"])
    assert r["cases_lost"] == ["c0"] and r["verdict"] == "trade_off"
