"""Section 10A.3: roles, task-dependent model selection and the orchestrator link. No model is called; nothing in Echo is changed."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
OLLAMA = "mac:ollama:qwen3.5:9b-q4_K_M"
LLAMA = "mac:ollama:llama3.1:8b"
EMBED = "mac:ollama:nomic-embed-text:latest"
PARAKEET, WHISPER = "mac:hf:mlx-community/parakeet-tdt-0.6b-v2", "mac:hf:mlx-community/whisper-large-v3-turbo"
TTS, SPK = "mac:hf:mlx-community/Qwen3-TTS-12Hz-0.6B-Base-bf16", "mac:onnx:speaker/wespeaker_en_voxceleb_resnet34.onnx"
CLAUDE, TOWER = "cloud:claude:sonnet", "tower:llama.cpp-vulkan:Qwen_Qwen3.5-9B-Q4_K_M.gguf"


@pytest.fixture()
def Q(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path / "evolve"))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    echo = tmp_path / "echo"
    for d in ("config", "memory", "tts", "core"):
        (echo / d).mkdir(parents=True)
    (echo / "config" / "echo.yaml").write_text("llm:\n  model: qwen3.5:9b-q4_K_M   # standard engine\n  think: false\n")
    (echo / "memory" / "embed.py").write_text('"""x"""\nMODEL = "nomic-embed-text"\n')
    (echo / "config" / "voice.json").write_text(json.dumps({"stt": "parakeet"}))
    (echo / "tts" / "service.py").write_text('MODEL = os.environ.get("ECHO_TTS_MODEL", "mlx-community/Qwen3-TTS-12Hz-0.6B-Base-bf16")\n')
    (echo / "core" / "config.py").write_text('    speaker_model: str = "models/speaker/wespeaker_en_voxceleb_resnet34.onnx"\n')
    from evolve import audit, gate, paths
    from evolve.models import registry, roles
    from evolve.orchestrator import reason, resources
    paths.ensure()
    monkeypatch.setattr(gate, "allowed", lambda: True)
    return type("Q", (), dict(R=registry, S=roles, reason=reason, res=resources, audit=audit, echo=echo, tmp=tmp_path))


def mk(Q, mid, where="mac", state="active", caps=None, family=None, checksum=None, disk=None):
    Q.R.upsert(mid, name=mid.split(":", 2)[-1], where=where, engine="e", state=state)
    if caps is not None:
        Q.R.annotate(mid, "capabilities", caps, "estimated", "test")
    if family:
        Q.R.annotate(mid, "family", family, "estimated", "test")
    if checksum:
        Q.R.set_verified(mid, "checksum", {"sha256": checksum, "basis": "computed"}, "hash", "hash")
    if disk is not None:
        Q.R.set_verified(mid, "hardware", {"disk_gb": disk}, "fs", "filesystem")
    return mid


def full(Q, cloud=True):
    mk(Q, OLLAMA, caps=["completion", "vision", "tools"], family="qwen35")
    mk(Q, LLAMA, state="dormant", caps=["completion"], family="llama")
    mk(Q, EMBED, caps=["embedding"], family="nomic-bert")
    mk(Q, PARAKEET, caps=["speech-recognition"])
    mk(Q, WHISPER, state="dormant", caps=["speech-recognition"])
    mk(Q, TTS, caps=["speech-synthesis"])
    mk(Q, SPK, caps=["speaker-embedding"])
    mk(Q, TOWER, "tower", state="dormant", caps=["completion"], family="qwen", disk=5.75)
    if cloud:
        mk(Q, CLAUDE, "cloud", caps=["completion"])
    return Q.S.observe(Q.echo)


def budget(local=True, tower=True, vram=8.5):
    return {"local": {"available": local, "why": "free" if local else "waiting: conversation"}, "tower": {"available": tower, "why": "online" if tower else "Tower offline", "vram_budget_gb": vram}}


# ---------- observing Echo's configuration ----------
def test_roles_are_read_from_echos_own_configuration(Q):
    r = full(Q)
    assert r["ok"] and set(r["roles_without"]) == {"classification", "dialogue_interpretation"}
    t = Q.S.table()
    assert [a["model_id"] for a in t["system1"]["assignments"]] == [OLLAMA, LLAMA] and t["system1"]["assignments"][1]["auto"] == 0 and t["system1"]["assignments"][1]["rank"] == 5
    assert t["system2"]["assignments"][0]["model_id"] == OLLAMA and t["vision"]["assignments"][0]["model_id"] == OLLAMA and t["embedding"]["assignments"][0]["model_id"] == EMBED
    assert [a["model_id"] for a in t["audio_stt"]["assignments"]] == [PARAKEET, WHISPER] and t["audio_tts"]["assignments"][0]["model_id"] == TTS and t["audio_speaker"]["assignments"][0]["model_id"] == SPK
    assert [a["model_id"] for a in t["evaluation"]["assignments"]] == [CLAUDE, OLLAMA] and [a["rank"] for a in t["evaluation"]["assignments"]] == [0, 1]
    assert "config/echo.yaml" in t["system1"]["assignments"][0]["source"] and "MANUAL rollback" in t["system1"]["assignments"][1]["reason"]


def test_a_role_with_no_model_says_why_it_has_none(Q):
    full(Q)
    t = Q.S.table()
    assert t["dialogue_interpretation"]["assignments"] == [] and "rule-based" in t["dialogue_interpretation"]["note"] and "EDIM" in t["dialogue_interpretation"]["note"]
    assert "controller" in t["classification"]["note"]
    r = Q.S.resolve("classification")
    assert r["model"] is None and "rule-based" in r["why"][0] and r["degraded"] is False


def test_without_a_hosted_reviewer_the_local_model_is_the_first_reviewer(Q):
    full(Q, cloud=False)
    assert [(a["model_id"], a["rank"]) for a in Q.S.table()["evaluation"]["assignments"]] == [(OLLAMA, 0)]


def test_models_the_registry_does_not_have_are_simply_not_assigned(Q):
    mk(Q, OLLAMA, caps=["completion"])
    r = Q.S.observe(Q.echo)
    assert r["ok"] and set(r["roles_with_a_model"]) == {"system1", "system2", "evaluation"}
    assert Q.S.observe(Q.tmp / "empty")["ok"]                                                  # no configuration at all: nothing assigned, nothing breaks


def test_observing_again_replaces_observed_rows_and_leaves_proposals_alone(Q):
    full(Q)
    n = len(Q.S.rows(basis="observed"))
    Q.S.propose("system1", TOWER, "faster on the Tower")
    full(Q)
    assert len(Q.S.rows(basis="observed")) == n and len(Q.S.rows(basis="proposed")) == 1


def test_observing_changes_nothing_in_echo(Q):
    before = {str(p): p.stat().st_mtime_ns for p in Q.echo.rglob("*") if p.is_file()}
    full(Q)
    assert {str(p): p.stat().st_mtime_ns for p in Q.echo.rglob("*") if p.is_file()} == before


# ---------- proposals are not assignments ----------
def test_a_proposed_assignment_is_never_used_until_it_is_approved(Q):
    full(Q)
    assert Q.S.propose("system1", TOWER, "faster on the Tower", "echo")["ok"] and Q.S.rows("system1", "proposed")[0]["auto"] == 0
    r = Q.S.resolve("system1")
    assert r["model"] == OLLAMA                                                                    # unchanged
    assert not Q.S.propose("nope", TOWER, "x")["ok"] and not Q.S.propose("system1", "mac:nope", "x")["ok"] and not Q.S.propose("system1", TOWER, "")["ok"]
    assert any(e["event"] == "models.role_proposed" for e in Q.audit.tail(5)) and Q.audit.verify()["ok"]
    assert Q.S.propose("system1", TOWER, "again")["ok"] and len(Q.S.rows("system1", "proposed")) == 1


def test_there_is_no_way_to_create_an_approved_assignment_here(Q):
    import inspect
    assert not hasattr(Q.S, "approve") and not hasattr(Q.S, "assign") and "basis" not in inspect.signature(Q.S.propose).parameters
    full(Q)
    assert {r["basis"] for r in Q.S.rows()} == {"observed"}


# ---------- choosing a model for a task ----------
def test_the_primary_is_chosen_and_explained(Q):
    full(Q)
    r = Q.S.resolve("system1")
    assert r["model"] == OLLAMA and r["rank"] == 0 and r["degraded"] is False and r["skipped"] == [] and "config/echo.yaml" in r["why"][0]
    assert Q.S.resolve("nonsense")["model"] is None


def test_a_manual_rollback_is_never_chosen_automatically(Q):
    full(Q)
    Q.R.set_state(OLLAMA, "retired", "owner", "test")
    r = Q.S.resolve("system1")
    assert r["model"] is None and r["degraded"] is True and r["skipped"] == [{"model": OLLAMA, "why": "state is retired"}]      # llama3.1 (manual rollback) is NOT offered


def test_retired_and_isolated_models_are_skipped_with_the_reason(Q):
    full(Q)
    Q.R.set_state(CLAUDE, "experimental", "verify", "checksum mismatch")
    r = Q.S.resolve("evaluation")
    assert r["model"] == OLLAMA and r["degraded"] is True and r["rank"] == 1 and "isolated, cannot be used" in r["skipped"][0]["why"]


def test_independence_exclusion_and_local_only(Q):
    full(Q)
    assert Q.S.resolve("evaluation", exclude=(CLAUDE,))["model"] == OLLAMA
    r = Q.S.resolve("evaluation", local_only=True)
    assert r["model"] == OLLAMA and "must stay local" in r["skipped"][0]["why"]


def test_needed_capabilities_must_be_present(Q):
    full(Q)
    assert Q.S.resolve("system1", needs={"capabilities": ["tools"]})["model"] == OLLAMA
    r = Q.S.resolve("system1", needs={"capabilities": ["thinking"]})
    assert r["model"] is None and "lacks a needed capability: thinking" in r["skipped"][0]["why"]
    mk(Q, "mac:hf:unknown-caps")                                                                   # capabilities never set = unknown = does not qualify
    assert Q.S.resolve("system1", needs={"capabilities": ["tools"]})["model"] == OLLAMA


def test_verified_integrity_can_be_required(Q):
    full(Q)
    Q.R.set_verified(OLLAMA, "checksum", {"sha256": "a" * 64}, "hash", "hash")
    assert Q.S.resolve("system1", require_verified=True)["model"] == OLLAMA
    Q.R.invalidate(OLLAMA, "checksum", {"sha256": "b" * 64}, "changed", "hash")
    r = Q.S.resolve("system1", require_verified=True)
    assert r["model"] is None and "checksum is not verified" in r["skipped"][0]["why"]
    assert Q.S.resolve("evaluation", require_verified=True)["model"] == CLAUDE                       # a hosted model has no local file to verify


def test_a_busy_mac_skips_language_models_but_not_embeddings_or_speech(Q):
    full(Q)
    busy = budget(local=False)
    r = Q.S.resolve("system1", budget=busy)
    assert r["model"] is None and "the Mac's model is busy: waiting: conversation" in r["skipped"][0]["why"]
    for role, want in (("embedding", EMBED), ("audio_stt", PARAKEET), ("audio_tts", TTS), ("audio_speaker", SPK)):
        assert Q.S.resolve(role, budget=busy)["model"] == want, role


def test_the_tower_is_chosen_only_when_it_is_available_and_the_model_fits(Q):
    full(Q)
    with Q.S._conn() as c:
        c.execute("INSERT INTO model_roles (role, rank, model_id, basis, source, auto, reason, created, by) VALUES ('system2', 1, ?, 'observed', 'test fallback', 1, 't', 0, 'config')", (TOWER,))
    Q.R.set_state(OLLAMA, "retired", "owner", "test")
    assert Q.S.resolve("system2", budget=budget())["model"] == TOWER
    off = Q.S.resolve("system2", budget=budget(tower=False))
    assert off["model"] is None and "the Tower is unavailable" in off["skipped"][-1]["why"]
    small = Q.S.resolve("system2", budget=budget(vram=4.0))
    assert small["model"] is None and "needs about 5.75 GB; the Tower budget is 4 GB" in small["skipped"][-1]["why"]
    assert Q.S.resolve("system2", needs={"vram_gb": 9.0}, budget=budget(vram=8.5))["model"] is None


def test_an_unusable_hosted_model_degrades_to_the_local_fallback(Q):
    full(Q)
    r = Q.S.resolve("evaluation", usable_cloud=lambda m: (False, "daily budget of 30 calls used"))
    assert r["model"] == OLLAMA and r["degraded"] is True and r["skipped"] == [{"model": CLAUDE, "why": "hosted model unavailable: daily budget of 30 calls used"}]
    assert Q.S.resolve("evaluation", usable_cloud=lambda m: (True, ""))["model"] == CLAUDE


def test_nothing_usable_returns_no_model_not_an_exception(Q):
    full(Q)
    for m in (CLAUDE, OLLAMA):
        Q.R.set_state(m, "retired", "owner", "t")
    r = Q.S.resolve("evaluation")
    assert r["model"] is None and r["degraded"] is True and [s["model"] for s in r["skipped"]] == [CLAUDE, OLLAMA]


def test_resolving_works_with_the_real_resource_budget_shape(Q):
    full(Q)
    snap = {"mac": {"reachable": True, "free_percent": 60, "total_gb": 16}, "scheduler": {"reachable": True, "background": "waiting", "reason": "conversation", "running": [], "memory_free_percent": 60, "min_free_percent": 10},
            "ollama": {"reachable": True, "resident": [], "resident_gb": 0.0}, "tower": {"online": True, "reason": "", "trusted_gpu": "RX 6700", "bridge_budget_gb": 8.5}}
    b = Q.res.budget(snap, cfg={"tower": {"use": True}}, allowed=True)
    assert "busy" in Q.S.resolve("system1", budget=b)["skipped"][0]["why"] and Q.S.resolve("audio_stt", budget=b)["model"] == PARAKEET


# ---------- when several models should contribute ----------
def test_one_model_is_enough_unless_the_answer_needs_more(Q):
    full(Q)
    p = Q.S.consult_plan()
    assert p["multi_model"] is False and p["calls"] == 1 and [s["role"] for s in p["steps"]] == ["system1"] and p["independent"] is None
    assert Q.S.consult_plan(confidence=0.9)["multi_model"] is False


@pytest.mark.parametrize("kw,why", [({"stakes": "high"}, "high stakes"), ({"confidence": 0.4}, "low confidence"), ({"contradictions": 2}, "2 contradiction(s)")])
def test_stakes_low_confidence_or_contradictions_justify_more_models(Q, kw, why):
    full(Q)
    p = Q.S.consult_plan(**kw)
    assert p["multi_model"] is True and any(why in w for w in p["why"]) and [s["role"] for s in p["steps"]] == ["system1", "system2", "evaluation"] and p["calls"] == 3
    rev = p["steps"][2]
    assert rev["model"] == CLAUDE and p["independent"] is True and rev["note"] is None
    assert "same model as the fast pass" in p["steps"][1]["note"]                                       # one local model serves both pathways, and the plan says so


def test_the_reviewer_is_a_different_model_or_the_review_is_marked_not_independent(Q):
    full(Q, cloud=False)
    p = Q.S.consult_plan(stakes="high")
    assert p["steps"][2]["model"] == OLLAMA and p["independent"] is False and "not independent" in p["steps"][2]["note"]
    full(Q)                                                                                          # a hosted reviewer exists again
    assert Q.S.consult_plan(stakes="high")["independent"] is True
    assert Q.S.consult_plan(stakes="high", local_only=True)["independent"] is False                 # local only: the same model reviews
    Q.R.upsert("mac:ollama:other", name="other", where="mac", state="active")
    with Q.S._conn() as c:
        c.execute("INSERT INTO model_roles (role, rank, model_id, basis, source, auto, reason, created, by) VALUES ('system2', 0, 'mac:ollama:other', 'observed', 't', 1, 't', 0, 'config')")
        c.execute("DELETE FROM model_roles WHERE role='system2' AND model_id=?", (OLLAMA,))
    assert Q.S.consult_plan(stakes="high")["steps"][1]["note"] is None                               # a different deliberate model: no such note


def test_a_reviewer_of_the_same_family_is_not_independent(Q):
    full(Q)
    Q.R.annotate(CLAUDE, "family", "qwen", "estimated", "test: pretend it is the same family as the drafter")
    p = Q.S.consult_plan(stakes="high")
    assert p["steps"][2]["model"] == CLAUDE and p["independent"] is False and "same model family" in p["steps"][2]["note"]


def test_the_plan_respects_the_budget_and_never_exceeds_three_calls(Q):
    full(Q)
    p = Q.S.consult_plan(stakes="high", budget=budget(local=False), usable_cloud=lambda m: (False, "capped"))
    assert p["calls"] == 0 and all(s["model"] is None for s in p["steps"]) and len(p["steps"]) == 3
    assert Q.S.consult_plan(stakes="high", contradictions=3, confidence=0.1)["calls"] <= 3


# ---------- families and providers ----------
@pytest.mark.parametrize("a,b,expect", [(OLLAMA, TOWER, True), (OLLAMA, LLAMA, False), (OLLAMA, "mac:hf:unknown-family", None), (OLLAMA, "mac:nope", None), ("mac:nope", "mac:nope2", None)])
def test_same_family_is_true_false_or_unknown(Q, a, b, expect):
    full(Q)
    mk(Q, "mac:hf:unknown-family")
    assert Q.S.same_family(a, b) is expect


def test_providers_map_to_registry_models(Q):
    full(Q)
    assert Q.S.provider_model("local-ollama", "system2") == OLLAMA and Q.S.provider_model("local-ollama") == OLLAMA
    assert Q.S.provider_model("claude") == CLAUDE and Q.S.provider_model("gpt") is None and Q.S.provider_model("tower") is None and Q.S.provider_model("whatever") is None


# ---------- comparing answers ----------
def A(model, answer, conf=0.8):
    return {"model": model, "answer": answer, "confidence": conf}


def test_agreeing_answers_are_not_a_conflict(Q):
    r = Q.S.detect_conflict([A("a", "The Tower has a 10 GB RX 6700 graphics card."), A("b", "The Tower has the RX 6700 graphics card with 10 GB.")])
    assert r["conflict"] is False and r["verdict"] == "the answers agree" and r["needs_review"] is False and r["pairs"][0]["similarity"] > 0.5


@pytest.mark.parametrize("x,y,why", [("Yes, it is safe.", "No, it is not safe.", "opposite answers"), ("It uses 8 GB of memory.", "It uses 12 GB of memory.", "different numbers"),
                                     ("Riverside is a town in Ohio.", "Banana bread needs ripe fruit and walnuts.", "little in common")])
def test_clear_disagreements_are_conflicts_and_nobody_is_picked(Q, x, y, why):
    r = Q.S.detect_conflict([A("a", x, 0.9), A("b", y, 0.5)])
    assert r["conflict"] is True and r["needs_review"] is True and any(why in w for w in r["reasons"]) and "nobody is picked" in r["verdict"]
    assert "winner" not in r and "chosen" not in r


def test_a_number_that_only_adds_detail_is_not_a_conflict_and_one_answer_is_just_one(Q):
    assert Q.S.detect_conflict([A("a", "It has 8 GB of memory."), A("b", "It has 8 GB of memory and 4 cores.")])["conflict"] is False
    one = Q.S.detect_conflict([A("a", "Only one.")])
    assert one["conflict"] is False and one["verdict"] == "only one answer" and Q.S.detect_conflict([])["pairs"] == []


def test_conflict_detection_is_deterministic(Q):
    ans = [A("a", "Yes, 8 GB."), A("b", "No, 12 GB."), A("c", "Yes, 8 GB of memory.")]
    assert Q.S.detect_conflict(ans) == Q.S.detect_conflict(list(ans)) and len(Q.S.detect_conflict(ans)["pairs"]) == 3


# ---------- the orchestrator link ----------
def test_the_reasoning_role_table_names_the_registry_model(Q):
    full(Q)

    class P:
        def __init__(self, id, where):
            self.id, self.where = id, where

        def configured(self):
            return True, ""
    cfg = {"providers": {"claude": {"enabled": True, "daily_calls": 30}}}
    rows = {r["role"]: r for r in Q.reason.role_table(cfg, {"local-ollama": P("local-ollama", "local"), "claude": P("claude", "cloud")})}
    assert rows["system1"]["model"] == OLLAMA and rows["system2"]["model"] == OLLAMA and rows["evaluator"]["provider"] == "claude" and rows["evaluator"]["model"] == CLAUDE


def test_an_empty_registry_changes_nothing_in_the_reasoning_table(Q):
    class P:
        id, where = "local-ollama", "local"

        def configured(self):
            return True, ""
    rows = {r["role"]: r for r in Q.reason.role_table({"providers": {}}, {"local-ollama": P()})}
    assert rows["system1"]["provider"] == "local-ollama" and rows["system1"]["model"] is None


class Fake:
    def __init__(self, id, replies, where="local"):
        self.id, self.kind, self.where, self.replies, self.prompts = id, id, where, list(replies), []

    def configured(self):
        return True, ""

    def ask(self, prompt, system="", max_tokens=500, timeout=60):
        self.prompts.append(prompt)
        return json.dumps(self.replies.pop(0))


def run_answer(Q):
    draft = {"answer": "Paris", "confidence": 0.4, "basis": "evidence"}
    deep = {"answer": "Paris", "confidence": 0.8, "basis": "evidence"}
    loc, cl = Fake("local-ollama", [draft, deep]), Fake("claude", [{"verdict": "agree", "confidence": 0.9, "issues": []}], "cloud")
    ev = [{"content": "The capital of France is Paris.", "claim_class": "inferred", "confidence": 0.8}]
    return Q.reason.answer("What is the capital of France?", providers={"local-ollama": loc, "claude": cl}, cfg={"providers": {"claude": {"enabled": True, "daily_calls": 30}}}, evidence=ev, use_cache=False)


def test_a_reviewer_from_the_same_family_is_not_independent_in_a_real_answer(Q):
    full(Q)
    Q.R.annotate(CLAUDE, "family", "qwen", "estimated", "test: same family as the local drafter")
    r = run_answer(Q)
    assert r["pathway"] == "system2" and r["evaluator"]["provider"] == "claude" and r["evaluator"]["independent"] is False
    assert any("same model family" in d for d in r["degraded"]) and r["confidence"] <= 0.8


def test_a_different_family_stays_independent_and_unknown_families_change_nothing(Q):
    full(Q)
    assert run_answer(Q)["evaluator"]["independent"] is True                                          # claude's family unknown: nothing changes
    Q.R.annotate(CLAUDE, "family", "claude", "estimated", "test")
    assert run_answer(Q)["evaluator"]["independent"] is True and not any("same model family" in d for d in run_answer(Q)["degraded"])


# ---------- the dashboard block ----------
def test_the_dashboard_block_summarises_roles_and_never_raises(Q):
    from evolve.orchestrator import view
    full(Q)
    m = view._models()
    assert m["summary"]["models"] == 9 and m["roles"]["system1"] == {"model": OLLAMA, "fallbacks": 0, "manual_rollbacks": 1, "note": None}
    assert m["roles"]["classification"]["model"] is None and "rule-based" in m["roles"]["classification"]["note"] and m["roles"]["audio_stt"]["fallbacks"] == 1
    assert json.dumps(m) and len(json.dumps(m)) < 6000


def test_the_snapshot_carries_the_models_block_even_when_it_fails(Q, monkeypatch):
    from evolve.orchestrator import view
    assert "models" in view.snapshot({k: (lambda: {"reachable": False, "online": False}) for k in ("mac", "scheduler", "ollama", "tower")})
    monkeypatch.setattr(view, "_models", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert view._safe(view._models) == {"error": "RuntimeError"}


# ---------- it calls no model and changes nothing ----------
def test_no_code_path_calls_a_model_or_changes_echo(Q):
    src = (Path(__file__).resolve().parents[1] / "evolve" / "models" / "roles.py").read_text().split('"""', 2)[2]
    for bad in ("httpx", "/api/generate", "/api/chat", "keep_alive", "subprocess", "write_text", "write_bytes", "unlink", "echo.yaml\", \"w", ".ask("):
        assert bad not in src, bad


@pytest.mark.skipif(not (Path(__file__).resolve().parents[1] / "config" / "echo.yaml").is_file(), reason="not Echo's checkout")
def test_real_configuration_smoke(Q):
    real = Path(__file__).resolve().parents[1]
    Q.R.upsert("mac:ollama:" + (Q.S.D.conversation_model(real) or "x"), name="m", where="mac", state="active")
    r = Q.S.observe(real)
    assert r["ok"] and "classification" in r["roles_without"] and "dialogue_interpretation" in r["roles_without"]


# ---------- Orchestrator routing through the registry (final steps) ----------
def _P(id_, where="local", ok=True):
    class A:
        kind = id_

        def configured(self):
            return (ok, "" if ok else "no key")
    a = A()
    a.id, a.where = id_, where
    return a


def test_routing_follows_an_approved_promotion_but_never_skips_usable(Q):
    from evolve.models import evaluation as EV, migration as M
    from evolve import pin
    full(Q)
    cfg = {"providers": {"claude": {"enabled": True, "daily_calls": 30}}}
    provs = {"local-ollama": _P("local-ollama"), "claude": _P("claude", "cloud")}
    run = Q.reason.Run(provs, cfg)
    assert run.pick("evaluator", "x") == "claude" and run.registry_first("evaluator", "x") == "claude"     # observed: the outside reviewer first
    # the owner approves the local model as the reviewer: routing follows the registry
    pin.set_pin("4821")
    Q.R.set_verified(LLAMA, "checksum", {"sha256": "ab" * 32, "basis": "computed"}, "h", "hash")
    Q.R.annotate(LLAMA, "license", {"id": "MIT"}, "estimated", "t")
    Q.R.annotate(LLAMA, "source", "Ollama library (pulled)", "estimated", "t")
    Q.R.set_verified(OLLAMA, "checksum", {"sha256": "cd" * 32, "basis": "computed"}, "h", "hash")
    Q.R.annotate(OLLAMA, "license", {"id": "Apache-2.0"}, "estimated", "t")
    Q.R.annotate(OLLAMA, "source", "Ollama library (pulled)", "estimated", "t")
    Q.R.annotate(CLAUDE, "capabilities", ["completion"], "estimated", "t")
    Q.R.annotate(CLAUDE, "source", "Anthropic (hosted service, the owner's account)", "estimated", "t")
    EV.add_set("s", [{"id": f"c{i}", "prompt": f"q{i}", "checks": [{"type": "contains", "value": f"a{i}"}]} for i in range(6)])
    mk_run = lambda mid, ok: EV.run(mid, "s", lambda m, p: ("A" + p[1:]) if ok else "no")["run"]            # noqa: E731
    b, c = mk_run(CLAUDE, False), mk_run(OLLAMA, True)
    r = M.request("evaluation", OLLAMA, "local review", b, c)
    assert r["ok"], r
    M.approve(r["id"], "4821")
    assert Q.S.primary("evaluation") == OLLAMA
    assert Q.reason.Run(provs, cfg).pick("evaluator", "x") == "local-ollama"
    assert Q.reason.role_table(cfg, provs)[2]["routing"] == "registry"
    # a promoted provider that is NOT usable is skipped: claude not enabled and local missing -> falls back down the old order
    only_claude = {"claude": _P("claude", "cloud")}
    assert Q.reason.Run(only_claude, {"providers": {"claude": {"enabled": True, "daily_calls": 30}}}).pick("evaluator", "x") == "claude"


def test_explicit_config_beats_the_registry(Q):
    full(Q)
    cfg = {"reason": {"roles": {"evaluator": ["local-ollama"]}}, "providers": {"claude": {"enabled": True, "daily_calls": 30}}}
    run = Q.reason.Run({"local-ollama": _P("local-ollama"), "claude": _P("claude", "cloud")}, cfg)
    assert run.registry_first("evaluator", "x") is None and run.pick("evaluator", "x") == "local-ollama"


def test_empty_registry_leaves_routing_exactly_as_before(Q):
    provs = {"local-ollama": _P("local-ollama"), "claude": _P("claude", "cloud")}
    run = Q.reason.Run(provs, {"providers": {"claude": {"enabled": True, "daily_calls": 30}}})
    assert run.registry_first("system1", "x") is None and run.pick("system1", "x") == "local-ollama" and run.pick("evaluator", "x") == "claude"


def test_registry_failure_never_breaks_picking(Q, monkeypatch):
    full(Q)
    monkeypatch.setattr(Q.S, "resolve", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert Q.reason.Run({"local-ollama": _P("local-ollama")}, {}).pick("system1", "x") == "local-ollama"


def test_provider_of_mapping(Q):
    p = Q.reason.provider_of
    assert (p(OLLAMA), p(CLAUDE), p(TOWER), p(PARAKEET), p(None)) == ("local-ollama", "claude", None, None, None)


def test_registry_routing_respects_the_independence_exclusion(Q):
    full(Q)
    cfg = {"providers": {"claude": {"enabled": True, "daily_calls": 30}}}
    run = Q.reason.Run({"local-ollama": _P("local-ollama"), "claude": _P("claude", "cloud")}, cfg)
    assert run.pick("evaluator", "x", exclude={"claude"}) == "local-ollama"
