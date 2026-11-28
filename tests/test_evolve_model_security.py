"""Section 10A.7: production_ok and the security gate on promotion."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_evolve_model_evaluation import CASES, runner  # noqa: F401,E402
from tests.test_evolve_model_roles import CLAUDE, LLAMA, OLLAMA, Q, full  # noqa: F401,E402


@pytest.fixture()
def X(Q):
    full(Q)
    from evolve.models import migration, security
    return type("X", (), dict(Q=Q, s=security, m=migration))


def good(X, mid=LLAMA):
    X.Q.R.set_verified(mid, "checksum", {"sha256": "ab" * 32, "basis": "computed"}, "h", "hash")
    X.Q.R.annotate(mid, "license", {"id": "MIT"}, "estimated", "t")
    X.Q.R.annotate(mid, "source", "huggingface.co/org/model", "estimated", "t")


def failing(r):
    return {c["check"] for c in r["checks"] if not c["ok"]}


def test_all_good_passes_with_caveats(X):
    good(X)
    r = X.s.production_ok(LLAMA)
    assert r["ok"] and any("licence" in c for c in r["caveats"]) and any("source" in c for c in r["caveats"])


def test_each_check_can_fail_alone(X):
    good(X)
    X.Q.R.annotate(LLAMA, "license", {"id": "unrecognised"}, "estimated", "t")
    assert failing(X.s.production_ok(LLAMA)) == {"licence"}
    good(X)
    X.Q.R.annotate(LLAMA, "source", "some random site", "estimated", "t")
    assert failing(X.s.production_ok(LLAMA)) == {"source"}
    good(X)
    X.Q.R.set_state(LLAMA, "experimental", by="owner", reason="t")
    assert failing(X.s.production_ok(LLAMA)) == {"isolation"}


def test_unverified_checksum_and_missing_fields_fail(X):
    r = X.s.production_ok(LLAMA)                       # nothing recorded
    assert not r["ok"] and {"checksum", "licence", "source"} <= failing(r)
    assert not X.s.production_ok("mac:nope")["ok"]


def test_hosted_model_passes_with_a_caveat_not_silently(X):
    X.Q.R.annotate(CLAUDE, "source", "Anthropic (hosted service, the owner's account)", "estimated", "t")
    r = X.s.production_ok(CLAUDE)
    assert r["ok"] and any("hosted" in c for c in r["caveats"])


def test_promotion_cannot_skip_the_security_gate(X):
    from evolve import pin
    from evolve.models import evaluation as EV
    pin.set_pin("4821")
    EV.add_set("s", CASES)
    X.Q.R.set_verified(LLAMA, "checksum", {"sha256": "ab" * 32, "basis": "computed"}, "h", "hash")        # checksum only: no licence, no source
    b, c = EV.run(OLLAMA, "s", runner(True, fail=("1",)))["run"], EV.run(LLAMA, "s", runner(True))["run"]
    r = X.m.request("system1", LLAMA, "r", b, c)
    assert not r["ok"] and "security" in r["why"]
    X.m.EXTRA_GATES.clear()                            # clearing extras cannot remove it
    assert not X.m.request("system1", LLAMA, "r", b, c)["ok"]
    good(X)
    assert X.m.request("system1", LLAMA, "r", b, c)["ok"]


def test_reads_only():
    src = (Path(__file__).resolve().parents[1] / "evolve/models/security.py").read_text()
    for bad in ("set_state", "annotate", "set_verified", "invalidate", "httpx", "subprocess", ".write", "INSERT"):
        assert bad not in src
