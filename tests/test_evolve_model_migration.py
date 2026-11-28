"""Section 10A.6: promotion is PIN-gated, evidence-gated, reversible. Throwaway PIN in an isolated EVOLVE_ROOT; no model is called; Echo's configuration is never touched."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_evolve_model_evaluation import CASES, runner  # noqa: F401,E402
from tests.test_evolve_model_roles import CLAUDE, LLAMA, OLLAMA, Q, full  # noqa: F401,E402

PIN = "4821"


@pytest.fixture()
def M(Q):
    from evolve import pin
    from evolve.models import evaluation, migration, residency
    pin.set_pin(PIN)
    full(Q)
    Q.R.set_verified(LLAMA, "checksum", {"sha256": "ab" * 32, "basis": "computed"}, "hash", "hash")
    Q.R.annotate(LLAMA, "license", {"id": "Apache-2.0"}, "estimated", "t")
    Q.R.annotate(LLAMA, "source", "Ollama library (pulled)", "estimated", "t")
    Q.R.annotate(CLAUDE, "source", "Anthropic (hosted service, the owner's account)", "estimated", "t")
    evaluation.add_set("s", CASES)
    return type("M", (), dict(Q=Q, m=migration, ev=evaluation, res=residency, pin=pin))


def runs(M, cand_ok=True, base_fail=("1", "2")):
    return (M.ev.run(OLLAMA, "s", runner(True, fail=base_fail))["run"], M.ev.run(LLAMA, "s", runner(cand_ok))["run"])


def req(M, **kw):
    b, c = runs(M, **kw)
    return M.m.request("system1", LLAMA, "better on the test set", b, c)


def test_request_changes_nothing(M):
    before = M.Q.S.primary("system1")
    r = req(M)
    assert r["ok"] and r["status"] == "pending" and M.Q.S.primary("system1") == before == OLLAMA
    assert M.Q.S.rows(basis="approved") == []


def test_approve_needs_the_right_pin(M):
    mid = req(M)["id"]
    for bad in ("", "0000", None, "abcd"):
        assert not M.m.approve(mid, bad)["ok"]
    assert M.Q.S.primary("system1") == OLLAMA and M.m.get(mid)["status"] == "pending"
    r = M.m.approve(mid, PIN)
    assert r["ok"] and M.Q.S.primary("system1") == LLAMA and r["previous"] == OLLAMA


def test_wrong_pins_lock_out_even_the_right_pin(M):
    mid = req(M)["id"]
    for _ in range(10):
        M.m.approve(mid, "1111")
    r = M.m.approve(mid, PIN)
    assert not r["ok"] and "locked" in r["why"]


def test_no_evidence_or_bad_evidence_is_refused(M):
    assert not M.m.request("system1", LLAMA, "r")["ok"]
    b, c = runs(M, cand_ok=False)                       # candidate worse
    r = M.m.request("system1", LLAMA, "r", b, c)
    assert not r["ok"] and "evidence" in r["why"]
    bg, cg = runs(M)
    b2 = M.ev.run(LLAMA, "s", runner(False))["run"]     # baseline run is NOT the current primary (it is the candidate, and worse)
    r = M.m.request("system1", LLAMA, "r", b2, cg)
    assert not r["ok"] and "baseline = current primary" in r["why"]


def test_isolated_retired_uncapable_unverified_refused(M):
    b, c = runs(M)
    M.Q.R.set_state(LLAMA, "experimental", by="owner", reason="t")
    assert "state" in M.m.request("system1", LLAMA, "r", b, c)["why"]
    M.Q.R.set_state(LLAMA, "dormant", by="owner", reason="t")
    r = M.m.request("vision", LLAMA, "r", b, c)
    assert not r["ok"] and "capability" in r["why"]


def test_unverified_checksum_refused(M):
    from evolve.models.registry import invalidate
    invalidate(LLAMA, "checksum", {"sha256": "00" * 32, "basis": "computed"}, "t", "hash")
    assert "integrity" in req(M)["why"]


def test_already_primary_refused(M):
    assert "primary" in M.m.request("system1", OLLAMA, "r", 1, 1)["why"]


def test_gate_rechecked_at_approval(M):
    mid = req(M)["id"]
    M.Q.R.set_state(LLAMA, "experimental", by="owner", reason="isolated after the request")
    r = M.m.approve(mid, PIN)
    assert not r["ok"] and "no longer passes" in r["why"] and M.Q.S.primary("system1") == OLLAMA


def test_rollback_needs_pin_and_restores(M):
    mid = req(M)["id"]
    M.m.approve(mid, PIN)
    assert not M.m.rollback(mid, "x", "0000")["ok"] and M.Q.S.primary("system1") == LLAMA
    assert not M.m.rollback(mid, "", PIN)["ok"]
    r = M.m.rollback(mid, "regressed", PIN)
    assert r["ok"] and r["now_primary"] == OLLAMA and M.m.get(mid)["status"] == "rolled_back"


def test_rollback_restores_previous_approved(M):
    a = req(M)["id"]
    M.m.approve(a, PIN)
    M.Q.R.set_verified(CLAUDE, "checksum", {"sha256": "cd" * 32, "basis": "computed"}, "h", "hash")
    M.Q.R.annotate(CLAUDE, "capabilities", ["completion"], "estimated", "t")
    base = M.ev.run(LLAMA, "s", runner(True, fail=("1", "2")))["run"]
    cand = M.ev.run(CLAUDE, "s", runner(True))["run"]
    b = M.m.request("system1", CLAUDE, "next", base, cand)
    assert b["ok"], b
    M.m.approve(b["id"], PIN)
    assert M.Q.S.primary("system1") == CLAUDE and M.m.get(a)["status"] == "superseded"
    M.m.rollback(b["id"], "no", PIN)
    assert M.Q.S.primary("system1") == LLAMA and M.m.get(a)["status"] == "approved"


def test_reject_needs_no_pin_and_changes_nothing(M):
    mid = req(M)["id"]
    assert M.m.reject(mid, "no")["ok"] and not M.m.approve(mid, PIN)["ok"] and M.Q.S.primary("system1") == OLLAMA


def test_proposals_and_observe_do_not_create_or_erase_approval(M):
    M.Q.S.propose("system1", LLAMA, "please")
    assert M.Q.S.primary("system1") == OLLAMA
    mid = req(M)["id"]
    M.m.approve(mid, PIN)
    M.Q.S.observe(M.Q.echo)
    assert M.Q.S.primary("system1") == LLAMA


def test_promotion_does_not_unprotect_the_running_model(M):
    b, c = runs(M)
    for role in ("system1", "system2"):
        M.m.approve(M.m.request(role, LLAMA, "r", b, c)["id"], PIN)
    assert M.Q.S.primary("system1") == M.Q.S.primary("system2") == LLAMA
    assert OLLAMA in M.res.protected_models() and LLAMA in M.res.protected_models()


def test_extra_security_gate_can_block(M):
    M.m.EXTRA_GATES.append(lambda role, model: (False, "source not trusted"))
    try:
        assert "source not trusted" in req(M)["why"]
    finally:
        M.m.EXTRA_GATES.clear()


def test_only_approve_writes_an_approved_assignment_and_echo_config_untouched(M):
    root = Path(__file__).resolve().parents[1] / "evolve"
    writers = [f.name for f in root.rglob("*.py") if "INTO model_roles" in f.read_text() and "'approved'" in f.read_text() and f.name != "roles.py"]
    assert writers == ["migration.py"]
    cfg = M.Q.echo / "config" / "echo.yaml"
    before = cfg.read_bytes()
    M.m.approve(req(M)["id"], PIN)
    assert cfg.read_bytes() == before


def test_decide_promotion_from_the_screen_needs_the_pin(M):
    from evolve import decide
    mid = req(M)["id"]
    assert not decide.run("promotion", mid, "approve", "0000")["ok"] and M.Q.S.primary("system1") == OLLAMA
    assert decide.run("promotion", mid, "approve", PIN)["ok"] and M.Q.S.primary("system1") == LLAMA
    assert not decide.run("promotion", mid, "rollback", "0000")["ok"] and M.Q.S.primary("system1") == LLAMA
    assert decide.run("promotion", mid, "rollback", PIN)["ok"] and M.Q.S.primary("system1") == OLLAMA
