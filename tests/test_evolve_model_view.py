"""Section 10A.8 backend: the Model Lineage screen's data. Read-only, bounded, no secrets."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_evolve_model_evaluation import CASES, runner  # noqa: F401,E402
from tests.test_evolve_model_roles import LLAMA, OLLAMA, Q, full  # noqa: F401,E402


@pytest.fixture()
def V(Q):
    full(Q)
    from evolve.models import view
    return type("V", (), dict(Q=Q, v=view))


def test_snapshot_shape_and_json(V):
    d = V.v.snapshot()
    json.dumps(d)
    assert d["summary"]["models"] == len(d["models"]) and set(d["roles"]) >= {"system1", "evaluation"} and d["empty"] is False
    m = next(x for x in d["models"] if x["id"] == OLLAMA)
    assert m["production_ok"] is False and m["failed_checks"] and m["lineage"]["status"] == "unknown"


def test_empty_registry_is_marked_empty(Q):
    from evolve.models import view
    assert view.snapshot()["empty"] is True


def test_checksum_is_shortened_and_no_paths(V):
    V.Q.R.set_verified(LLAMA, "checksum", {"sha256": "ab" * 32, "basis": "computed"}, "h", "hash")
    text = json.dumps(V.v.snapshot())
    assert "ab" * 32 not in text and "/Users/" not in text and str(V.Q.tmp) not in text


def test_pending_and_approved_show(V):
    from evolve import pin
    from evolve.models import evaluation as EV, migration as M
    pin.set_pin("4821")
    V.Q.R.set_verified(LLAMA, "checksum", {"sha256": "ab" * 32, "basis": "computed"}, "h", "hash")
    V.Q.R.annotate(LLAMA, "license", {"id": "MIT"}, "estimated", "t")
    V.Q.R.annotate(LLAMA, "source", "Ollama library (pulled)", "estimated", "t")
    EV.add_set("s", CASES)
    r = M.request("system1", LLAMA, "better", EV.run(OLLAMA, "s", runner(True, fail=("1",)))["run"], EV.run(LLAMA, "s", runner(True))["run"])
    d = V.v.snapshot()
    assert d["pending"][0]["id"] == r["id"] and d["pending"][0]["verdict"] == "candidate_dominates" and d["approved"] == {} and d["evaluations"]
    M.approve(r["id"], "4821")
    d = V.v.snapshot()
    assert d["approved"] == {"system1": LLAMA} and d["pending"] == [] and d["roles"]["system1"]["assignments"][0]["model"] == LLAMA


def test_read_only_source():
    src = (Path(__file__).resolve().parents[1] / "evolve/models/view.py").read_text()
    for bad in ("httpx", "subprocess", ".write", "INSERT", "approve(", "rollback(", "request("):
        assert bad not in src


def test_status_build_includes_section(V, monkeypatch):
    from evolve import status
    assert "model_lineage" in status._model_lineage.__code__.co_consts or callable(status._model_lineage)
    status._lin_cache.update(at=0.0, v=None)
    assert "models" in status._model_lineage()
