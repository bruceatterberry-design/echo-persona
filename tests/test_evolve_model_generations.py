"""Section 10A.2: generation associations. RECORDS ONLY: a model change never creates a generation, an isolated model is never carried forward, weights are never copied."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
H1, H2 = "a" * 64, "b" * 64


@pytest.fixture()
def G(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, gate, paths
    from evolve.models import discover, generations, lineage, registry, verify
    paths.ensure()
    monkeypatch.setattr(gate, "allowed", lambda: True)
    monkeypatch.setattr(generations.gate, "allowed", lambda: True)
    return type("G", (), dict(R=registry, E=lineage, N=generations, D=discover, V=verify, gate=gate, audit=audit, tmp=tmp_path))


def mk(G, mid, where="mac", state=None):
    G.R.upsert(mid, name=mid.split(":")[-1], where=where, engine="e", state=state)
    return mid


def gen(G, n, label="plan"):
    return G.N.draft(n, label)


# ---------- drafts ----------
def test_a_draft_is_a_plan_and_says_so(G):
    r = G.N.draft(1, "first milestone", "owner")
    assert r["ok"] and r["status"] == "draft" and "no Echo generation was created or promoted" in r["note"]
    assert G.N.get(1)["label"] == "first milestone" and any(e["event"] == "models.generation_draft" for e in G.audit.tail(5)) and G.audit.verify()["ok"]


@pytest.mark.parametrize("n,label", [(0, "x"), (-1, "x"), ("1", "x"), (1.5, "x"), (1, ""), (1, "   "), (1, "y" * 121)])
def test_bad_drafts_are_refused(G, n, label):
    assert not G.N.draft(n, label)["ok"] and G.N.generations() == []


def test_a_generation_number_is_used_once_and_a_closed_gate_opens_nothing(G, monkeypatch):
    assert G.N.draft(1, "a")["ok"] and not G.N.draft(1, "b")["ok"]
    monkeypatch.setattr(G.N.gate, "allowed", lambda: False)
    assert not G.N.draft(2, "c")["ok"] and not G.N.associate(1, mk(G, "mac:a"), "added")["ok"]


def test_a_model_can_only_be_recorded_in_an_existing_open_draft(G):
    a = mk(G, "mac:a")
    r = G.N.associate(1, a, "added")
    assert not r["ok"] and "open a draft first" in r["why"] and "never creates a generation" in r["why"]
    gen(G, 1)
    assert not G.N.associate(1, "mac:nope", "added")["ok"] and not G.N.associate(1, a, "sold")["ok"]
    with G.N._conn() as c:
        c.execute("UPDATE model_gen_meta SET status='approved' WHERE generation=1")
    r = G.N.associate(1, a, "added")
    assert not r["ok"] and "closed" in r["why"]


# ---------- the actions ----------
def test_first_generation_adds_and_cannot_inherit(G):
    gen(G, 1)
    a = mk(G, "mac:a")
    assert not G.N.associate(1, a, "inherited")["ok"] and "no earlier generation" in G.N.associate(1, a, "inherited")["why"]
    assert G.N.associate(1, a, "added")["ok"] and not G.N.associate(1, a, "added")["ok"]                   # one record per model per generation
    assert G.N.active_models(1) == [a]


def test_inherited_and_added_must_match_what_the_previous_generation_had(G):
    a, b = mk(G, "mac:a"), mk(G, "mac:b")
    gen(G, 1)
    G.N.associate(1, a, "added")
    gen(G, 2)
    assert "use 'inherited'" in G.N.associate(2, a, "added")["why"] and "use 'added'" in G.N.associate(2, b, "inherited")["why"]
    assert G.N.associate(2, a, "inherited")["ok"] and G.N.associate(2, b, "added")["ok"] and sorted(G.N.active_models(2)) == [a, b]


def test_replacing_a_model_needs_a_reason_and_records_the_old_one_as_retired(G):
    old, new = mk(G, "mac:llama"), mk(G, "mac:qwen")
    gen(G, 1)
    G.N.associate(1, old, "added")
    gen(G, 2)
    assert not G.N.associate(2, new, "replaced", "", replaces=old)["ok"] and "reason" in G.N.associate(2, new, "replaced", "", replaces=old)["why"]
    for bad in (None, new, "mac:nope"):
        assert not G.N.associate(2, new, "replaced", "faster", replaces=bad)["ok"]
    assert not G.N.associate(2, new, "replaced", "faster", replaces=mk(G, "mac:never-present"))["ok"]
    assert G.N.associate(2, new, "replaced", "faster and better at tools", replaces=old)["ok"]
    recs = {r["model_id"]: r for r in G.N.rows(2)}
    assert recs[old]["action"] == "retired" and "replaced by mac:qwen" in recs[old]["reason"] and recs[new]["replaces"] == old
    assert G.N.active_models(2) == [new] and G.N.diff(1, 2)["replaced"] == [{"old": old, "new": new, "reason": "faster and better at tools"}]


def test_adapted_and_fine_tuned_need_their_lineage_edge_and_a_reason(G):
    base = mk(G, "mac:base")
    lora, ft = mk(G, "mac:lora"), mk(G, "mac:ft")
    gen(G, 1)
    G.N.associate(1, base, "added")
    gen(G, 2)
    G.N.carry_forward(2)
    for model, action in ((lora, "adapted"), (ft, "fine_tuned")):
        r = G.N.associate(2, model, action, "trained")
        assert not r["ok"] and "record the lineage edge first" in r["why"]
    G.E.add_estimated(lora, "lora_on", base, "training log")
    G.E.add_estimated(ft, "fine_tuned_from", base, "training log")
    assert "reason" in G.N.associate(2, lora, "adapted", "")["why"]
    a = G.N.associate(2, lora, "adapted", "replay of 50 corrections")
    f = G.N.associate(2, ft, "fine_tuned", "full fine-tune")
    assert a["ok"] and a["lineage_status"] == "estimated" and f["ok"]
    wrong = mk(G, "mac:wrong")
    G.E.add_estimated(wrong, "quantized_from", base, "doc")
    assert not G.N.associate(2, wrong, "fine_tuned", "x")["ok"]                                        # a quantization is not a fine-tune


def test_the_lineage_status_of_an_adaptation_is_recorded(G):
    base = mk(G, "mac:base")
    G.R.set_verified(base, "checksum", {"sha256": H1, "basis": "computed"}, "hash", "hash")
    lora = mk(G, "mac:lora")
    G.E.link_by_declared_hash(lora, "lora_on", H1, "adapter metadata")
    gen(G, 1)
    G.N.associate(1, base, "added")
    gen(G, 2)
    G.N.carry_forward(2)
    assert G.N.associate(2, lora, "adapted", "replay")["lineage_status"] == "verified"


def test_retiring_needs_a_reason_and_a_model_that_was_there(G):
    a, b = mk(G, "mac:a"), mk(G, "mac:b")
    gen(G, 1)
    G.N.associate(1, a, "added")
    gen(G, 2)
    assert not G.N.associate(2, a, "retired", "")["ok"] and not G.N.associate(2, b, "retired", "old")["ok"]
    assert G.N.associate(2, a, "retired", "no longer needed")["ok"] and G.N.active_models(2) == [] and G.N.diff(1, 2)["retired"] == [{"model": a, "reason": "no longer needed"}]


# ---------- isolated models are never carried forward ----------
def test_an_isolated_model_cannot_be_inherited_added_or_used_as_a_replacement(G):
    good, bad, new = mk(G, "mac:good"), mk(G, "mac:bad"), mk(G, "mac:new")
    gen(G, 1)
    G.N.associate(1, good, "added")
    G.N.associate(1, bad, "added")
    G.R.set_state(bad, "experimental", "verify", "checksum mismatch")
    gen(G, 2)
    for action, kw in (("inherited", {}), ("added", {}), ("replaced", {"replaces": good, "reason": "x"})):
        r = G.N.associate(2, bad, action, kw.get("reason", ""), replaces=kw.get("replaces"))
        assert not r["ok"] and "isolated" in r["why"], action
    assert G.N.associate(2, bad, "retired", "failed its checksum")["ok"]


def test_carry_forward_skips_what_is_mentioned_and_blocks_isolated_models(G):
    a, b, c = mk(G, "mac:a"), mk(G, "mac:b"), mk(G, "mac:c")
    gen(G, 1)
    for m in (a, b, c):
        G.N.associate(1, m, "added")
    G.R.set_state(c, "experimental", "verify", "mismatch")
    gen(G, 2)
    G.N.associate(2, b, "retired", "dropped")
    out = G.N.carry_forward(2)
    assert out["carried"] == [a] and out["blocked"] == [{"model": c, "why": out["blocked"][0]["why"]}] and "isolated" in out["blocked"][0]["why"]
    assert G.N.active_models(2) == [a] and G.N.carry_forward(2)["carried"] == []                       # nothing carried twice; the isolated one still needs a decision
    assert not G.N.carry_forward(1)["ok"] and not G.N.carry_forward(7)["ok"]


# ---------- no model change creates a generation ----------
def test_nothing_but_a_draft_call_ever_creates_a_generation(G):
    G.D.cloud(G.tmp)                                                                                     # discovery
    mid = mk(G, "mac:a")
    G.R.set_state(mid, "retired", "owner", "x")
    G.R.set_verified(mid, "checksum", {"sha256": H1}, "hash", "hash")
    G.R.annotate(mid, "family", "llama", "estimated", "doc")
    G.E.add_estimated(mid, "derived_from", "someone/upstream", "model card")
    assert G.N.generations() == []
    root = Path(__file__).resolve().parents[1] / "evolve" / "models"
    for f in ("registry.py", "discover.py", "verify.py", "lineage.py"):
        assert "generations" not in (root / f).read_text().split('"""', 2)[2] and ".draft(" not in (root / f).read_text(), f


# ---------- reading ----------
def test_show_diff_and_history_across_three_generations(G):
    a, b, c, d = (mk(G, f"mac:{x}") for x in "abcd")
    gen(G, 1)
    for m in (a, b):
        G.N.associate(1, m, "added")
    gen(G, 2)
    assert G.N.associate(2, c, "replaced", "better", replaces=b)["ok"]            # replacements and retirements first ...
    assert G.N.carry_forward(2)["carried"] == [a]                                   # ... then carry the rest forward
    gen(G, 3)
    G.N.carry_forward(3)
    G.N.associate(3, d, "added")
    assert sorted(G.N.active_models(3)) == [a, c, d] and G.N.previous(3) == 2
    assert G.N.diff(1, 3) == {"from": 1, "to": 3, "kept": [a], "added": [c, d], "dropped": [b], "replaced": [], "retired": []}
    assert G.N.diff(1, 2)["replaced"][0]["old"] == b
    assert [(h["generation"], h["action"]) for h in G.N.history_of(b)] == [(1, "added"), (2, "retired")]
    s = G.N.show(2)
    assert s["ok"] and s["status"] == "draft" and sorted(s["present"]) == [a, c] and {r["action"] for r in s["records"]} == {"inherited", "replaced", "retired"}
    assert not G.N.show(9)["ok"]


# ---------- reproducible configuration ----------
def test_a_snapshot_holds_references_not_weights_and_says_how_firmly_each_is_pinned(G):
    ol, hf, tw, cl = mk(G, "mac:ollama:qwen3.5:9b-q4_K_M"), mk(G, "mac:hf:mlx-community/parakeet-tdt-0.6b-v2"), mk(G, "tower:llama.cpp-vulkan:x.gguf", "tower"), mk(G, "cloud:claude:sonnet", "cloud")
    G.R.set_verified(ol, "checksum", {"sha256": H1, "basis": "computed"}, "hash", "hash")
    G.R.set_verified(ol, "artifact_id", {"manifest_sha256": "m" * 64}, "Ollama", "ollama")
    G.R.set_verified(ol, "version", "9b-q4_K_M", "Ollama", "ollama")
    G.R.set_verified(hf, "artifact_id", {"commit": "c" * 40}, "hf", "hf-cache")
    G.R.set_verified(hf, "name", "mlx-community/parakeet-tdt-0.6b-v2", "hf", "hf-cache")
    gen(G, 1, "baseline")
    for m in (ol, hf, tw, cl):
        G.N.associate(1, m, "added")
    r = G.N.snapshot(1)
    assert r["ok"] and r["models"] == 4 and r["pinned"] == {"verified checksum": 1, "artifact id (not hashed here)": 1, "name only": 2} and r["fully_reproducible"] is False and r["bytes"] < 50_000
    assert r["all_local_models_pinned"] is False
    snap = G.N.get_snapshot(1)
    by = {m["id"]: m for m in snap["models"]}
    assert snap["weights_copied"] is False and by[ol]["recover"].startswith("ollama pull qwen3.5") and by[ol]["checksum"]["status"] == "verified" and by[ol]["checksum"]["value"]["sha256"] == H1
    assert "commit " + "c" * 40 in by[hf]["recover"] and "Tower" in by[tw]["recover"] and "hosted" in by[cl]["recover"]
    assert "weights" not in json.dumps([{k: v for k, v in m.items() if k != "recover"} for m in snap["models"]])


def test_a_snapshot_is_fully_reproducible_only_when_every_model_has_a_verified_checksum(G):
    a, b = mk(G, "mac:ollama:a"), mk(G, "mac:ollama:b")
    for m, h in ((a, H1), (b, H2)):
        G.R.set_verified(m, "checksum", {"sha256": h}, "hash", "hash")
    gen(G, 1)
    for m in (a, b):
        G.N.associate(1, m, "added")
    r = G.N.snapshot(1)
    assert r["fully_reproducible"] is True and r["all_local_models_pinned"] is True


def test_a_hosted_model_keeps_a_snapshot_from_being_fully_reproducible_but_not_from_pinning_the_local_ones(G):
    a, cl = mk(G, "mac:ollama:a"), mk(G, "cloud:claude:sonnet", "cloud")
    G.R.set_verified(a, "checksum", {"sha256": H1}, "hash", "hash")
    gen(G, 1)
    for m in (a, cl):
        G.N.associate(1, m, "added")
    r = G.N.snapshot(1)
    assert r["fully_reproducible"] is False and r["all_local_models_pinned"] is True


def test_a_snapshot_lists_only_present_models_and_needs_an_open_draft(G):
    a, b = mk(G, "mac:ollama:a"), mk(G, "mac:ollama:b")
    gen(G, 1)
    G.N.associate(1, a, "added")
    G.N.associate(1, b, "added")
    gen(G, 2)
    G.N.associate(2, a, "inherited")
    G.N.associate(2, b, "retired", "gone")
    assert [m["id"] for m in G.N.get_snapshot(2) or []] == [] and G.N.snapshot(2)["models"] == 1 and [m["id"] for m in G.N.get_snapshot(2)["models"]] == [a]
    assert not G.N.snapshot(9)["ok"]
    with G.N._conn() as c:
        c.execute("UPDATE model_gen_meta SET status='approved' WHERE generation=2")
    assert not G.N.snapshot(2)["ok"] and G.N.get_snapshot(3) is None


def test_the_empty_snapshot_is_never_called_reproducible(G):
    gen(G, 1)
    r = G.N.snapshot(1)
    assert r["ok"] and r["models"] == 0 and r["fully_reproducible"] is False


def test_a_model_already_carried_forward_cannot_then_be_replaced_in_the_same_generation(G):
    old, new = mk(G, "mac:old"), mk(G, "mac:new")
    gen(G, 1)
    G.N.associate(1, old, "added")
    gen(G, 2)
    G.N.carry_forward(2)
    r = G.N.associate(2, new, "replaced", "better", replaces=old)
    assert not r["ok"] and "already has a record" in r["why"]
