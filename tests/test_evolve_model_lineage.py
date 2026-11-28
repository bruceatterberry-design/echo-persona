"""Section 10A.2: lineage edges. Ancestry is never invented: verified only by a declared hash that matches a VERIFIED checksum; everything else is a sourced estimate; no cycles."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

H1, H2 = "a" * 64, "b" * 64


@pytest.fixture()
def L(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, gate, paths
    from evolve.models import discover, lineage, registry
    paths.ensure()
    monkeypatch.setattr(gate, "allowed", lambda: True)
    return type("L", (), dict(R=registry, E=lineage, D=discover, audit=audit, tmp=tmp_path))


def mk(L, mid, kind="unknown", kind_status="unknown", checksum=None, verified=False):
    L.R.upsert(mid, name=mid, where="mac", kind=kind, kind_status=kind_status)
    if checksum:
        if verified:
            L.R.set_verified(mid, "checksum", {"sha256": checksum, "basis": "computed"}, "hash", "hash")
        else:
            L.R.annotate(mid, "checksum", {"sha256": checksum, "basis": "declared"}, "estimated", "manifest, not hashed")
    return mid


# ---------- estimated edges ----------
def test_an_estimated_edge_needs_a_source_and_valid_names(L):
    base, q = mk(L, "mac:base", "base", "estimated"), mk(L, "mac:q4")
    assert not L.E.add_estimated(q, "quantized_from", base, "")["ok"] and not L.E.add_estimated(q, "quantized_from", base, "   ")["ok"]
    assert not L.E.add_estimated(q, "magic_from", base, "doc")["ok"] and not L.E.add_estimated("mac:nope", "quantized_from", base, "doc")["ok"]
    assert not L.E.add_estimated(q, "quantized_from", "", "doc")["ok"] and not L.E.add_estimated(q, "quantized_from", q, "doc")["ok"]
    r = L.E.add_estimated(q, "quantized_from", base, "docs/MODEL_SETUP.md")
    assert r["ok"] and r["status"] == "estimated" and L.E.edges()[0]["status"] == "estimated" and L.E.edges()[0]["parent_id"] == base


def test_a_caller_can_not_make_an_edge_verified(L):
    import inspect
    assert "status" not in inspect.signature(L.E.add_estimated).parameters
    base, q = mk(L, "mac:base"), mk(L, "mac:q4")
    L.E.add_estimated(q, "quantized_from", base, "doc", by="owner")
    assert {e["status"] for e in L.E.edges()} == {"estimated"} and L.R.get(q)["fields"]["parent"]["status"] == "estimated"


def test_external_parents_are_flagged_and_typos_in_registry_ids_are_refused(L):
    c = mk(L, "mac:conv")
    r = L.E.add_estimated(c, "derived_from", "nvidia/parakeet-tdt-0.6b-v2", "model card")
    assert r["ok"] and L.E.edges()[0]["parent_external"] == "nvidia/parakeet-tdt-0.6b-v2" and L.E.edges()[0]["parent_id"] is None
    bad = L.E.add_estimated(c, "derived_from", "mac:ollama:qwen3.5:9b-q4_K_N", "doc")                       # looks like a registry id, does not exist
    assert not bad["ok"] and "typo" in bad["why"]


def test_no_cycles(L):
    a, b, c = (mk(L, f"mac:{x}") for x in "abc")
    assert L.E.add_estimated(a, "derived_from", b, "d")["ok"] and L.E.add_estimated(b, "derived_from", c, "d")["ok"]
    for child, parent in ((b, a), (c, a), (c, b)):
        r = L.E.add_estimated(child, "derived_from", parent, "d")
        assert not r["ok"] and "cycle" in r["why"], (child, parent)
    assert len(L.E.edges()) == 2


def test_the_relation_sets_the_kind_as_an_estimate_and_cannot_contradict_a_verified_kind(L):
    base, q, v = mk(L, "mac:base"), mk(L, "mac:q4"), mk(L, "mac:v", "base", "verified")
    L.E.add_estimated(q, "quantized_from", base, "doc")
    assert (L.R.get(q)["kind"], L.R.get(q)["kind_status"]) == ("quantized", "estimated")
    r = L.E.add_estimated(v, "quantized_from", base, "doc")
    assert not r["ok"] and "verified as base" in r["why"] and L.R.get(v)["kind"] == "base"


def test_duplicates_and_retracted_edges(L):
    base, q = mk(L, "mac:base"), mk(L, "mac:q4")
    a = L.E.add_estimated(q, "quantized_from", base, "doc")
    assert L.E.add_estimated(q, "quantized_from", base, "doc")["duplicate"] and len(L.E.edges()) == 1
    assert not L.E.retract(a["id"], "owner", "")["ok"] and L.E.retract(a["id"], "owner", "it was the other build")["ok"]
    assert L.E.edges() == [] and len(L.E.edges(include_retracted=True)) == 1
    again = L.E.add_estimated(q, "quantized_from", base, "doc")
    assert not again["ok"] and "retracted earlier" in again["why"]
    assert not L.E.retract(a["id"], "owner", "x")["ok"] and not L.E.retract(999, "owner", "x")["ok"]


def test_the_parent_field_follows_the_edges_and_goes_back_to_unknown(L):
    c, p1, p2 = mk(L, "mac:merged"), mk(L, "mac:p1"), mk(L, "mac:p2")
    e1 = L.E.add_estimated(c, "merged_from", p1, "recipe A")["id"]
    e2 = L.E.add_estimated(c, "merged_from", p2, "recipe A")["id"]
    f = L.R.get(c)["fields"]["parent"]
    assert f["value"] == [p1, p2] and f["status"] == "estimated"
    L.E.retract(e1, "owner", "wrong")
    assert L.R.get(c)["fields"]["parent"]["value"] == [p2]
    L.E.retract(e2, "owner", "wrong too")
    g = L.R.get(c)["fields"]["parent"]
    assert g["value"] is None and g["status"] == "unknown" and "retracted" in g["source"]


# ---------- verified edges ----------
def test_a_verified_edge_needs_a_declared_hash_that_matches_a_verified_checksum(L):
    base = mk(L, "mac:base", "base", "estimated", checksum=H1, verified=True)
    lora = mk(L, "mac:lora")
    for origin in ("echo", "owner", ""):
        assert not L.E.link_by_declared_hash(lora, "lora_on", H1, "adapter metadata", origin)["ok"]
    assert not L.E.link_by_declared_hash(lora, "lora_on", "xyz", "m")["ok"] and not L.E.link_by_declared_hash(lora, "lora_on", H2, "m")["ok"]
    r = L.E.link_by_declared_hash(lora, "lora_on", H1.upper(), "adapter metadata names its base's sha256")
    assert r["ok"] and r["status"] == "verified"
    e = L.E.edges()[0]
    assert e["status"] == "verified" and e["parent_id"] == base and e["evidence"] == {"declared_parent_sha256": H1, "parent_checksum_verified": True}
    m = L.R.get(lora)
    assert (m["kind"], m["kind_status"]) == ("lora_adapter", "verified") and m["fields"]["parent"] == {"value": [base], "status": "verified", "source": m["fields"]["parent"]["source"], "at": m["fields"]["parent"]["at"]}


def test_a_declared_checksum_that_was_never_hashed_does_not_count(L):
    mk(L, "mac:base", "base", "estimated", checksum=H1, verified=False)                                        # declared by a manifest, not computed here
    lora = mk(L, "mac:lora")
    r = L.E.link_by_declared_hash(lora, "lora_on", H1, "m")
    assert not r["ok"] and "VERIFIED" in r["why"] and L.E.edges() == []


def test_two_models_with_one_checksum_make_a_hash_link_ambiguous(L):
    mk(L, "mac:a", checksum=H1, verified=True)
    mk(L, "mac:b", checksum=H1, verified=True)
    assert "ambiguous" in L.E.link_by_declared_hash(mk(L, "mac:lora"), "lora_on", H1, "m")["why"]


def test_a_verified_edge_cannot_be_retracted_by_annotation_and_an_estimate_downgrades_the_field(L):
    base, other = mk(L, "mac:base", checksum=H1, verified=True), mk(L, "mac:other")
    lora = mk(L, "mac:lora")
    v = L.E.link_by_declared_hash(lora, "lora_on", H1, "m")["id"]
    assert not L.E.retract(v, "owner", "no")["ok"]
    L.E.add_estimated(lora, "lora_on", other, "a model card says it was trained on this one too")
    f = L.R.get(lora)["fields"]["parent"]
    assert f["status"] == "estimated" and set(f["value"]) == {base, other}                                    # the weakest edge wins
    assert any(h["field"] == "parent" and h["status"] == "estimated" for h in L.R.history(lora))             # and the history shows the downgrade
    assert {e["status"] for e in L.E.edges()} == {"verified", "estimated"}


def test_a_verified_hash_link_cannot_contradict_a_verified_kind_or_form_a_cycle(L):
    base = mk(L, "mac:base", "base", "verified", checksum=H1, verified=True)
    assert not L.E.link_by_declared_hash(base, "lora_on", H1, "m")["ok"]                                       # a model cannot be its own parent (excluded from the match)
    mk(L, "mac:child", checksum=H2, verified=True)
    assert L.E.link_by_declared_hash("mac:child", "derived_from", H1, "m")["ok"]
    r = L.E.link_by_declared_hash(base, "derived_from", H2, "m")
    assert not r["ok"] and ("cycle" in r["why"] or "verified as base" in r["why"])


# ---------- reading the lineage ----------
def test_no_edges_means_unknown_ancestry_never_a_guess(L):
    q = mk(L, "mac:ollama:qwen3.5")
    out = L.E.lineage(q)
    assert out == {"ok": True, "model": q, "known": False, "status": "unknown", "complete": False, "chain": [], "roots": [q]}
    assert not L.E.lineage("mac:nope")["ok"]


def test_a_chain_ends_at_a_base_model_and_its_status_is_the_weakest_link(L):
    base = mk(L, "mac:base", "base", "estimated", checksum=H1, verified=True)
    q = mk(L, "mac:q4", checksum=H2, verified=True)
    lora = mk(L, "mac:lora")
    L.E.link_by_declared_hash(q, "quantized_from", H1, "m")
    L.E.link_by_declared_hash(lora, "lora_on", H2, "m")
    full = L.E.lineage(lora)
    assert full["status"] == "verified" and full["complete"] and [c["relation"] for c in full["chain"]] == ["lora_on", "quantized_from"] and full["roots"] == [base]
    other = mk(L, "mac:other")
    L.E.add_estimated(other, "quantized_from", base, "doc")
    assert L.E.lineage(other)["status"] == "estimated"
    mixed = mk(L, "mac:mixed")
    L.E.add_estimated(mixed, "fine_tuned_from", lora, "training log")
    assert L.E.lineage(mixed)["status"] == "estimated" and len(L.E.lineage(mixed)["chain"]) == 3                # one estimated link makes the whole chain estimated


def test_a_chain_whose_ancestor_has_no_known_parent_is_incomplete(L):
    mid, child = mk(L, "mac:mid", "quantized", "estimated"), mk(L, "mac:child")
    L.E.add_estimated(child, "fine_tuned_from", mid, "doc")
    out = L.E.lineage(child)
    assert out["known"] and out["complete"] is False                                                           # mid says it is quantized, but from what is unknown
    ext = mk(L, "mac:ext")
    L.E.add_estimated(ext, "derived_from", "nvidia/parakeet-tdt-0.6b-v2", "model card")
    assert L.E.lineage(ext)["complete"] and L.E.lineage(ext)["roots"] == ["nvidia/parakeet-tdt-0.6b-v2"] and L.E.lineage(ext)["chain"][0]["external"] is True


def test_children_parents_descendants(L):
    base, a, b, c = mk(L, "mac:base"), mk(L, "mac:a"), mk(L, "mac:b"), mk(L, "mac:c")
    L.E.add_estimated(a, "quantized_from", base, "d")
    L.E.add_estimated(b, "quantized_from", base, "d")
    L.E.add_estimated(c, "fine_tuned_from", a, "d")
    assert {e["child"] for e in L.E.children(base)} == {a, b} and [e["parent"] for e in L.E.parents(c)] == [a]
    assert L.E.descendants(base) == [a, b, c] and L.E.descendants(c) == []
    assert {e["child"] for e in L.E.edges(a)} == {a, c}


# ---------- discovery and honesty on the real kinds of artifacts ----------
def test_discovery_seeds_only_the_documented_estimated_edges(L):
    from pathlib import Path
    echo = L.tmp / "echo"
    snap = echo / "models/hf/hub/models--mlx-community--parakeet-tdt-0.6b-v2/snapshots" / ("c" * 40)
    (echo / "models/hf/hub/models--mlx-community--parakeet-tdt-0.6b-v2/blobs").mkdir(parents=True)
    snap.mkdir(parents=True)
    (echo / "models/hf/hub/models--mlx-community--parakeet-tdt-0.6b-v2/blobs/x").write_bytes(b"w")
    import os
    os.symlink("../../blobs/x", snap / "model.safetensors")
    L.D.hf(echo)
    e = L.E.edges()
    assert len(e) == 1 and e[0]["relation"] == "derived_from" and e[0]["parent_external"] == "nvidia/parakeet-tdt-0.6b-v2" and e[0]["status"] == "estimated" and e[0]["by"] == "discovery"
    assert "tts/stt_service.py" in e[0]["source"]


def test_the_macs_and_the_towers_qwen_are_not_linked_by_guesswork(L):
    L.R.upsert("mac:ollama:qwen3.5:9b-q4_K_M", name="qwen3.5", where="mac")
    L.R.upsert("tower:llama.cpp-vulkan:Qwen_Qwen3.5-9B-Q4_K_M.gguf", name="q", where="tower")
    for mid in ("mac:ollama:qwen3.5:9b-q4_K_M", "tower:llama.cpp-vulkan:Qwen_Qwen3.5-9B-Q4_K_M.gguf"):
        assert L.E.lineage(mid)["known"] is False and L.E.lineage(mid)["status"] == "unknown"
    assert L.E.edges() == []


def test_edges_are_audited_and_the_module_touches_nothing_outside_the_registry(L):
    base, q = mk(L, "mac:base"), mk(L, "mac:q4")
    L.E.add_estimated(q, "quantized_from", base, "doc", by="owner")
    log = (L.tmp / "data" / "evolve" / "audit.jsonl").read_text() if (L.tmp / "data" / "evolve" / "audit.jsonl").exists() else json.dumps(L.audit.tail(10))
    assert "models.edge" in log and L.audit.verify()["ok"]
    src = (Path(__file__).resolve().parents[1] / "evolve" / "models" / "lineage.py").read_text().split('"""', 2)[2]
    for bad in ("write_text", "write_bytes", "unlink", "subprocess", "httpx", "keep_alive", "echo.yaml"):
        assert bad not in src, bad
