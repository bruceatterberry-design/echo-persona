"""Section 10A.1: Model Lineage Registry: store with provenance, read-only discovery, checksum verification. Fakes and temp folders only; no model is loaded; nothing live is touched."""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

QWEN_BLOB = b"qwen weights " * 1000
NOMIC_BLOB = b"nomic weights " * 500
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


@pytest.fixture()
def M(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path / "evolve"))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    echo, oroot = tmp_path / "echo", tmp_path / "ollama"
    (echo / "config").mkdir(parents=True)
    (echo / "memory").mkdir()
    (echo / "config" / "echo.yaml").write_text("llm:\n  # a comment\n  model: qwen3.5:9b-q4_K_M   # standard engine\n  think: false\n")
    (echo / "memory" / "embed.py").write_text('"""x"""\nMODEL = "nomic-embed-text"\n')
    (echo / "config" / "claude.json").write_text(json.dumps({"enabled": True, "model": "sonnet"}))
    for name, tag, blob in (("qwen3.5", "9b-q4_K_M", QWEN_BLOB), ("nomic-embed-text", "latest", NOMIC_BLOB)):
        d = sha(blob)
        (oroot / "blobs").mkdir(parents=True, exist_ok=True)
        (oroot / "blobs" / f"sha256-{d}").write_bytes(blob)
        mp = oroot / "manifests" / "registry.ollama.ai" / "library" / name
        mp.mkdir(parents=True, exist_ok=True)
        (mp / tag).write_text(json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:" + d, "size": len(blob)},
                                                      {"mediaType": "application/vnd.ollama.image.license", "digest": "sha256:" + "0" * 64, "size": 10}]}))
    from evolve import audit, gate, paths
    from evolve.models import discover, registry, verify
    paths.ensure()
    monkeypatch.setattr(gate, "allowed", lambda: True)
    return type("M", (), dict(R=registry, D=discover, V=verify, audit=audit, paths=paths, echo=echo, oroot=oroot, tmp=tmp_path))


def fake_fetch(models=None, show=None, ps=None, fail=False):
    models = models if models is not None else [
        {"name": "qwen3.5:9b-q4_K_M", "digest": "m" * 64, "size": 6_550_000_000, "details": {"family": "qwen35", "parameter_size": "9.0B", "quantization_level": "Q4_K_M", "format": "gguf", "parent_model": "model.gguf"}},
        {"name": "nomic-embed-text:latest", "digest": "n" * 64, "size": 274_000_000, "details": {"family": "nomic-bert", "parameter_size": "137M", "quantization_level": "F16", "format": "gguf", "parent_model": ""}},
        {"name": "llama3.1:8b", "digest": "l" * 64, "size": 4_920_000_000, "details": {"family": "llama", "parameter_size": "8.0B", "quantization_level": "Q4_K_M", "format": "gguf", "parent_model": ""}}]
    show = show if show is not None else {"qwen3.5:9b-q4_K_M": {"model_info": {"general.architecture": "qwen35", "general.parameter_count": 8953803264, "qwen35.context_length": 262144},
                                                                  "license": "  Apache License\n  Version 2.0, January 2004", "capabilities": ["completion", "vision", "tools", "thinking"]}}
    ps = ps if ps is not None else [{"name": "qwen3.5:9b-q4_K_M", "size": 4_810_000_000, "context_length": 8704}]

    def fetch(method, url, payload=None, timeout=5.0):
        if fail:
            raise ConnectionError("down")
        if url.endswith("/api/tags"):
            return {"models": models}
        if url.endswith("/api/ps"):
            return {"models": ps}
        if url.endswith("/api/show"):
            return show.get(payload["model"], {})
        raise AssertionError(url)
    return fetch


def new(M, mid="mac:ollama:x", **kw):
    kw.setdefault("name", "x")
    kw.setdefault("where", "mac")
    return M.R.upsert(mid, **kw)


# ---------- registry: provenance ----------
def test_unset_fields_read_as_unknown(M):
    new(M)
    m = M.R.get("mac:ollama:x")
    assert set(m["fields"]) == set(M.R.FIELDS) and all(f["status"] == "unknown" and f["value"] is None for f in m["fields"].values())
    assert M.R.completeness("mac:ollama:x") == {"verified": 0, "estimated": 0, "unknown": 16, "total": 16, "kind": "unknown", "kind_status": "unknown"}


def test_annotate_can_never_write_verified(M):
    new(M)
    r = M.R.annotate("mac:ollama:x", "family", "llama", "verified", "I am sure")
    assert not r["ok"] and "only discovery" in r["why"] and M.R.get("mac:ollama:x")["fields"]["family"]["status"] == "unknown"


def test_an_estimate_needs_a_source_and_unknown_clears_the_value(M):
    new(M)
    assert not M.R.annotate("mac:ollama:x", "family", "llama", "estimated", "")["ok"]
    assert M.R.annotate("mac:ollama:x", "family", "llama", "estimated", "docs/MODEL_SETUP.md")["ok"]
    f = M.R.get("mac:ollama:x")["fields"]["family"]
    assert f == {"value": "llama", "status": "estimated", "source": "docs/MODEL_SETUP.md", "at": f["at"]}
    assert M.R.annotate("mac:ollama:x", "family", "ignored", "unknown", "")["ok"] and M.R.get("mac:ollama:x")["fields"]["family"]["value"] is None


def test_annotate_validates_field_status_value_and_model(M):
    new(M)
    assert not M.R.annotate("mac:ollama:x", "colour", 1, "estimated", "s")["ok"] and not M.R.annotate("mac:ollama:x", "family", 1, "sure", "s")["ok"]
    assert not M.R.annotate("mac:ollama:x", "family", "y" * 5000, "estimated", "s")["ok"] and not M.R.annotate("mac:ollama:x", "family", object(), "estimated", "s")["ok"]
    assert not M.R.annotate("nope", "family", "a", "estimated", "s")["ok"]


def test_only_trusted_origins_may_write_verified(M):
    new(M)
    for origin in ("echo", "owner", "task", ""):
        assert not M.R.set_verified("mac:ollama:x", "family", "llama", "src", origin)["ok"]
    assert not M.R.set_verified("mac:ollama:x", "family", "llama", "", "ollama")["ok"] and not M.R.set_verified("mac:ollama:x", "nope", 1, "s", "ollama")["ok"]
    assert M.R.set_verified("mac:ollama:x", "family", "llama", "Ollama /api/tags", "ollama")["ok"] and M.R.get("mac:ollama:x")["fields"]["family"]["status"] == "verified"


def test_a_verified_value_is_never_overwritten_by_an_estimate_or_unknown(M):
    new(M)
    M.R.set_verified("mac:ollama:x", "family", "llama", "src", "ollama")
    for status in ("estimated", "unknown"):
        r = M.R.annotate("mac:ollama:x", "family", "qwen", status, "someone's guess")
        assert not r["ok"] and "verified" in r["why"]
    assert M.R.get("mac:ollama:x")["fields"]["family"]["value"] == "llama"


def test_a_changed_verified_value_is_recorded_never_silent(M):
    new(M)
    M.R.set_verified("mac:ollama:x", "quantization", "Q4", "src", "ollama")
    assert M.R.set_verified("mac:ollama:x", "quantization", "Q4", "src", "ollama")["changed"] is False
    M.R.set_verified("mac:ollama:x", "quantization", "Q8", "src", "ollama")
    h = [(x["old"], x["new"]) for x in M.R.history("mac:ollama:x") if x["field"] == "quantization"]
    assert h == [('"Q4"', '"Q8"'), (None, '"Q4"')]


def test_invalidate_is_the_only_way_down_and_keeps_the_old_value(M):
    new(M)
    M.R.set_verified("mac:ollama:x", "checksum", {"sha256": "a"}, "hash", "hash")
    assert not M.R.invalidate("mac:ollama:x", "checksum", {"sha256": "b"}, "why", "echo")["ok"]
    assert M.R.invalidate("mac:ollama:x", "checksum", {"sha256": "b"}, "file changed", "hash")["ok"]
    f = M.R.get("mac:ollama:x")["fields"]["checksum"]
    assert f["status"] == "estimated" and f["value"] == {"sha256": "b"} and '"a"' in M.R.history("mac:ollama:x")[0]["old"]
    assert any(e["event"] == "models.invalidated" for e in M.audit.tail(5))


def test_upsert_validation_and_state_rules(M):
    assert not M.R.upsert("a", name="a", where="moon")["ok"] and not M.R.upsert("a", name="a", where="mac", kind="magic")["ok"] and not M.R.upsert("", name="a", where="mac")["ok"]
    assert M.R.upsert("a", name="a", where="mac", state="active")["created"] is True and M.R.get("a")["state"] == "active"
    assert M.R.upsert("a", name="a2", where="mac", state="retired")["created"] is False and M.R.get("a")["state"] == "active"       # state is not changed by a refresh
    assert M.R.get("a")["name"] == "a2"
    M.R.upsert("v", name="v", where="mac", kind="quantized", kind_status="verified")
    M.R.upsert("v", name="v", where="mac", kind="base", kind_status="estimated")
    assert (M.R.get("v")["kind"], M.R.get("v")["kind_status"]) == ("quantized", "verified")                                        # a verified kind is not downgraded


def test_state_changes_are_audited_and_change_nothing_else(M):
    new(M)
    assert M.R.set_state("mac:ollama:x", "retired", "owner", "not used")["old"] == "dormant"
    assert not M.R.set_state("mac:ollama:x", "flying")["ok"] and not M.R.set_state("nope", "active")["ok"]
    assert any(e["event"] == "models.state" for e in M.audit.tail(5)) and M.audit.verify()["ok"]


def test_list_filter_and_summary(M):
    new(M, "mac:a", name="a")
    new(M, "tower:b", name="b", where="tower", state="active")
    assert [m["id"] for m in M.R.list_(where="tower")] == ["tower:b"] and [m["id"] for m in M.R.list_(state="dormant")] == ["mac:a"]
    assert M.R.summary() == {"models": 2, "by_where": {"mac": 1, "tower": 1}, "by_state": {"dormant": 1, "active": 1}}


# ---------- discovery: Ollama ----------
def test_ollama_discovery_records_verified_facts_and_estimates_apart(M):
    r = M.D.ollama(fake_fetch(), M.echo, M.oroot)
    assert r["ok"] and len(r["ids"]) == 3
    f = M.R.get("mac:ollama:qwen3.5:9b-q4_K_M")["fields"]
    assert (f["family"]["status"], f["family"]["value"]) == ("verified", "qwen35") and f["architecture"]["value"] == "qwen35" and f["quantization"]["value"] == "Q4_K_M"
    assert f["parameters"]["value"] == {"count": 8953803264, "label": "9.0B"} and f["context_window"]["value"] == {"native": 262144, "running": 8704}
    assert f["hardware"]["value"] == {"disk_gb": 6.55, "resident_gb": 4.81} and f["capabilities"]["value"] == ["completion", "vision", "tools", "thinking"]
    assert f["artifact_id"]["value"] == {"manifest_sha256": "m" * 64} and f["version"]["value"] == "9b-q4_K_M"
    assert f["license"]["status"] == "estimated" and f["license"]["value"]["id"] == "Apache-2.0"                                   # detected from text: an estimate
    assert f["source"]["status"] == "estimated" and f["engines"]["status"] == "estimated" and f["limitations"]["status"] == "unknown"


def test_ollamas_parent_model_file_name_is_never_taken_as_ancestry(M):
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    p = M.R.get("mac:ollama:qwen3.5:9b-q4_K_M")["fields"]["parent"]
    assert p["status"] == "unknown" and p["value"] is None and "model.gguf" in p["source"] and "not an ancestor" in p["source"]
    assert M.R.get("mac:ollama:llama3.1:8b")["fields"]["parent"]["status"] == "unknown"


def test_the_configured_models_are_active_and_the_rest_dormant(M):
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    states = {m["id"]: m["state"] for m in M.R.list_(where="mac")}
    assert states == {"mac:ollama:qwen3.5:9b-q4_K_M": "active", "mac:ollama:nomic-embed-text:latest": "active", "mac:ollama:llama3.1:8b": "dormant"}
    assert M.D.configured_models(M.echo) == {"qwen3.5:9b-q4_K_M", "nomic-embed-text"}


def test_the_declared_checksum_is_only_an_estimate_until_it_is_hashed(M):
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    c = M.R.get("mac:ollama:qwen3.5:9b-q4_K_M")["fields"]["checksum"]
    assert c["status"] == "estimated" and c["value"]["sha256"] == sha(QWEN_BLOB) and c["value"]["basis"] == "declared" and "not yet hashed" in c["source"]
    assert M.R.get("mac:ollama:llama3.1:8b")["fields"]["checksum"]["status"] == "unknown"           # no manifest here: nothing declared


def test_ollama_down_is_reported_and_changes_nothing(M):
    r = M.D.ollama(fake_fetch(fail=True), M.echo, M.oroot)
    assert r == {"ok": False, "why": "Ollama didn't answer (ConnectionError)", "ids": []} and M.R.list_() == []


def test_a_failing_show_call_still_registers_the_model(M):
    def f(method, url, payload=None, timeout=5.0):
        if url.endswith("/api/show"):
            raise TimeoutError()
        return fake_fetch()(method, url, payload, timeout)
    assert M.D.ollama(f, M.echo, M.oroot)["ok"] and M.R.get("mac:ollama:qwen3.5:9b-q4_K_M")["fields"]["name"]["status"] == "verified"


def test_a_repulled_model_invalidates_the_old_verification(M):
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    M.V.verify("mac:ollama:qwen3.5:9b-q4_K_M", M.echo, M.oroot)
    assert M.R.get("mac:ollama:qwen3.5:9b-q4_K_M")["fields"]["checksum"]["status"] == "verified"
    M.D.ollama(fake_fetch(), M.echo, M.oroot)                                                          # same digest: stays verified
    assert M.R.get("mac:ollama:qwen3.5:9b-q4_K_M")["fields"]["checksum"]["status"] == "verified"
    new_blob = b"a new build " * 900
    d = sha(new_blob)
    (M.oroot / "blobs" / f"sha256-{d}").write_bytes(new_blob)
    mp = M.oroot / "manifests/registry.ollama.ai/library/qwen3.5/9b-q4_K_M"
    mp.write_text(json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:" + d, "size": len(new_blob)}]}))
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    c = M.R.get("mac:ollama:qwen3.5:9b-q4_K_M")["fields"]["checksum"]
    assert c["status"] == "estimated" and c["value"]["sha256"] == d and "no longer applies" in c["source"]


def test_license_detection_is_conservative(M):
    D = M.D.detect_license
    assert D(None) is None and D("   ") is None
    assert D("Apache License\nVersion 2.0")["id"] == "Apache-2.0" and D("MIT License\n...")["id"] == "MIT" and D("some bespoke terms")["id"] == "unrecognised"
    assert D("LLAMA 3.1 COMMUNITY LICENSE AGREEMENT")["id"] == "Llama-3.1-Community" and len(D("MIT License")["text_sha256"]) == 16


# ---------- discovery: Hugging Face, ONNX, Tower, cloud ----------
def make_hf(M, repo="mlx-community/parakeet-tdt-0.6b-v2", content=b"safetensors " * 100, blob_name=None):
    d = M.echo / "models" / "hf" / "hub" / ("models--" + repo.replace("/", "--"))
    blobs, snap = d / "blobs", d / "snapshots" / ("c" * 40)
    blobs.mkdir(parents=True, exist_ok=True)
    snap.mkdir(parents=True, exist_ok=True)
    name = blob_name or sha(content)
    (blobs / name).write_bytes(content)
    (blobs / ("a" * 40)).write_text("{}")
    os.symlink(f"../../blobs/{name}", snap / "model.safetensors")
    os.symlink("../../blobs/" + "a" * 40, snap / "config.json")
    return snap


def test_hf_cache_discovery(M):
    make_hf(M)
    make_hf(M, "someone/unlisted-model-q4")
    r = M.D.hf(M.echo)
    assert r["ok"] and set(r["ids"]) == {"mac:hf:mlx-community/parakeet-tdt-0.6b-v2", "mac:hf:someone/unlisted-model-q4"}
    f = M.R.get("mac:hf:mlx-community/parakeet-tdt-0.6b-v2")
    assert f["state"] == "active" and f["fields"]["artifact_id"] == {"value": {"commit": "c" * 40}, "status": "verified", "source": "Hugging Face snapshot directory name", "at": f["fields"]["artifact_id"]["at"]}
    assert f["fields"]["source"]["value"] == "huggingface.co/mlx-community/parakeet-tdt-0.6b-v2" and f["fields"]["hardware"]["status"] == "verified"
    assert f["fields"]["parent"]["value"] == ["nvidia/parakeet-tdt-0.6b-v2"] and f["fields"]["parent"]["status"] == "estimated" and "tts/stt_service.py" in f["fields"]["parent"]["source"]       # follows the lineage edge
    assert f["kind"] == "derived" and f["kind_status"] == "estimated"
    eng = f["fields"]["engines"]
    assert eng["status"] == "estimated" and eng["value"][0] == "mlx" and "bfloat16" in eng["value"][1] and "Neural Engine" in eng["value"][1] and "tts/hw.py" in eng["source"]
    u = M.R.get("mac:hf:someone/unlisted-model-q4")
    assert u["state"] == "dormant" and u["fields"]["parent"]["status"] == "unknown" and u["fields"]["quantization"]["value"] == "q4" and u["kind"] == "unknown"


def test_hf_without_a_cache_says_so(M):
    assert M.D.hf(M.tmp / "nowhere") == {"ok": False, "why": "no Hugging Face cache here", "ids": []}


def test_retired_models_are_recorded_as_retired(M):
    make_hf(M, "mlx-community/chatterbox-multilingual-v3")
    M.D.hf(M.echo)
    assert M.R.get("mac:hf:mlx-community/chatterbox-multilingual-v3")["state"] == "retired"


def test_onnx_discovery_with_and_without_a_checksum_list(M):
    sp, fid = M.echo / "models" / "speaker", M.echo / "models" / "face-id"
    sp.mkdir(parents=True)
    fid.mkdir(parents=True)
    (sp / "wespeaker.onnx").write_bytes(b"w" * 50)
    (fid / "yunet.onnx").write_bytes(b"y" * 60)
    (fid / "SHA256SUMS").write_text(f"{sha(b'y' * 60)}  yunet.onnx\n")
    assert len(M.D.onnx(M.echo)["ids"]) == 2
    assert M.R.get("mac:onnx:face-id/yunet.onnx")["fields"]["checksum"]["status"] == "estimated" and M.R.get("mac:onnx:speaker/wespeaker.onnx")["fields"]["checksum"]["status"] == "unknown"


def tower_models(available=True, loaded=False):
    return lambda: ({"available": True, "gpu": {"name": "AMD Radeon RX 6700", "vram_total_gb": 9.98, "budget_gb": 8.5, "holder": "conversation"}, "runtimes": ["llama.cpp-vulkan", "onnx-directml"],
                     "models": [{"name": "gemma-4-12B-it-Q4_K_M.gguf", "runtime": "llama.cpp-vulkan", "format": "gguf", "quant": "q4_k_m", "size_gb": 7.14, "loaded": loaded},
                                {"name": "Qwen_Qwen3.5-9B-Q4_K_M.gguf", "runtime": "llama.cpp-vulkan", "format": "gguf", "quant": "q4_k_m", "size_gb": 5.75, "loaded": False},
                                {"name": "minilm.onnx", "runtime": "onnx-directml", "format": "onnx", "quant": None, "size_gb": 0.08, "loaded": False}]}
                    if available else {"available": False, "reason": "The Tower is offline"})


def test_tower_discovery_uses_the_bridge_and_never_assumes_mlx(M):
    r = M.D.tower(tower_models())
    assert r["ok"] and len(r["ids"]) == 3
    g = M.R.get("tower:llama.cpp-vulkan:gemma-4-12B-it-Q4_K_M.gguf")
    assert g["fields"]["engines"] == {"value": ["llama.cpp-vulkan"], "status": "verified", "source": "Tower bridge hub.models runtime", "at": g["fields"]["engines"]["at"]}
    assert g["fields"]["quantization"]["value"] == "q4_k_m" and g["fields"]["family"]["value"] == "gemma" and g["fields"]["family"]["status"] == "estimated"
    assert g["fields"]["checksum"]["status"] == "unknown" and "Tower-side" in g["fields"]["checksum"]["source"]
    assert M.D.devices()["bridge_budget_gb"] == 8.5 and M.D.devices()["vram_total_gb"] == 9.98
    assert all("mlx" not in json.dumps(m["fields"]["engines"]) for m in M.R.list_(where="tower"))


def test_tower_loaded_means_active(M):
    M.D.tower(tower_models(loaded=True))
    assert M.R.get("tower:llama.cpp-vulkan:gemma-4-12B-it-Q4_K_M.gguf")["state"] == "active"


def test_tower_offline_leaves_existing_rows_exactly_as_they_were(M):
    M.D.tower(tower_models())
    before = json.dumps([(m["id"], m["fields"], m["state"]) for m in M.R.list_(where="tower")], sort_keys=True)
    r = M.D.tower(tower_models(available=False))
    assert r["ok"] is False and "offline" in r["why"].lower()
    assert json.dumps([(m["id"], m["fields"], m["state"]) for m in M.R.list_(where="tower")], sort_keys=True) == before
    assert M.D.tower(lambda: (_ for _ in ()).throw(RuntimeError("bridge down")))["ok"] is False


def test_two_builds_of_one_model_are_two_unlinked_rows(M):
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    M.D.tower(tower_models())
    mac, tow = M.R.get("mac:ollama:qwen3.5:9b-q4_K_M"), M.R.get("tower:llama.cpp-vulkan:Qwen_Qwen3.5-9B-Q4_K_M.gguf")
    assert mac["id"] != tow["id"] and mac["fields"]["hardware"]["value"]["disk_gb"] != tow["fields"]["hardware"]["value"]["disk_gb"]
    assert tow["fields"]["parent"]["status"] == "unknown" and mac["fields"]["parent"]["status"] == "unknown"                            # no ancestry asserted between them


def test_cloud_model_is_recorded_without_inventing_a_version(M):
    assert M.D.cloud(M.echo)["ids"] == ["cloud:claude:sonnet"]
    c = M.R.get("cloud:claude:sonnet")
    assert c["state"] == "active" and c["fields"]["version"]["status"] == "unknown" and c["fields"]["name"]["value"] == "sonnet" and c["fields"]["checksum"]["status"] == "unknown"
    assert M.D.cloud(M.tmp / "none")["ok"] is False


def test_discover_all_isolates_each_source(M, monkeypatch):
    monkeypatch.setattr(M.D, "hf", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk error")))
    out = M.D.discover_all(fetch=fake_fetch(), root=M.echo, ollama_root=M.oroot, models_fn=tower_models(available=False))
    assert out["ollama"]["ok"] and out["huggingface"] == {"ok": False, "why": "RuntimeError", "ids": []} and out["tower"]["ok"] is False and out["cloud"]["ok"]
    assert out["models"]["models"] == 4 and out["models"]["by_where"] == {"mac": 3, "cloud": 1}


# ---------- verification ----------
def test_ollama_verification_proves_integrity_and_says_origin_is_not_proven(M):
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    r = M.V.verify("mac:ollama:qwen3.5:9b-q4_K_M", M.echo, M.oroot)
    assert r["ok"] and r["matches_declared"] is True and r["sha256"] == sha(QWEN_BLOB)
    m = M.R.get("mac:ollama:qwen3.5:9b-q4_K_M")
    assert m["fields"]["checksum"]["status"] == "verified" and m["last_verified"] and "origin not proven" in m["fields"]["checksum"]["source"] and m["state"] == "active"


def test_a_checksum_mismatch_isolates_the_model_and_is_never_quiet(M):
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    (M.oroot / "blobs" / f"sha256-{sha(QWEN_BLOB)}").write_bytes(QWEN_BLOB + b"corruption")
    r = M.V.verify("mac:ollama:qwen3.5:9b-q4_K_M", M.echo, M.oroot)
    assert r["ok"] is False and r["mismatch"] and r["declared"] == sha(QWEN_BLOB) and r["computed"] != r["declared"]
    m = M.R.get("mac:ollama:qwen3.5:9b-q4_K_M")
    assert m["state"] == "experimental" and m["fields"]["checksum"]["status"] == "estimated" and m["fields"]["checksum"]["value"]["matches_declared"] is False
    assert any(e["event"] == "models.checksum_mismatch" for e in M.audit.tail(10)) and M.audit.verify()["ok"]


def test_missing_manifest_or_blob_changes_nothing(M):
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    assert M.V.verify("mac:ollama:llama3.1:8b", M.echo, M.oroot)["why"] == "no manifest found for this model"
    (M.oroot / "blobs" / f"sha256-{sha(NOMIC_BLOB)}").unlink()
    r = M.V.verify("mac:ollama:nomic-embed-text:latest", M.echo, M.oroot)
    assert r == {"ok": False, "why": "the model file is missing"} and M.R.get("mac:ollama:nomic-embed-text:latest")["state"] == "active"
    assert M.V.verify("nope", M.echo, M.oroot)["why"] == "no such model"


def test_onnx_verification_with_and_without_declared_digest(M):
    sp, fid = M.echo / "models" / "speaker", M.echo / "models" / "face-id"
    sp.mkdir(parents=True)
    fid.mkdir(parents=True)
    (sp / "w.onnx").write_bytes(b"w" * 50)
    (fid / "y.onnx").write_bytes(b"y" * 60)
    (fid / "SHA256SUMS").write_text(f"{sha(b'y' * 60)}  y.onnx\n")
    M.D.onnx(M.echo)
    ok = M.V.verify("mac:onnx:face-id/y.onnx", M.echo)
    assert ok["ok"] and ok["matches_declared"] is True
    no = M.V.verify("mac:onnx:speaker/w.onnx", M.echo)
    assert no["ok"] and no["matches_declared"] is None and "no declared digest" in json.dumps(M.R.get("mac:onnx:speaker/w.onnx")["fields"]["checksum"]["value"])
    (fid / "y.onnx").write_bytes(b"tampered")
    bad = M.V.verify("mac:onnx:face-id/y.onnx", M.echo)
    assert bad["mismatch"] and M.R.get("mac:onnx:face-id/y.onnx")["state"] == "experimental"


def test_hf_verification_never_raises_a_false_alarm_from_xet_style_names(M):
    """Found on the real Mac: a 64-hex blob name that is NOT the content's sha256 (Xet storage) made a healthy model look damaged."""
    make_hf(M, content=b"real weights " * 200, blob_name="f" * 64)
    M.D.hf(M.echo)
    r = M.V.verify("mac:hf:mlx-community/parakeet-tdt-0.6b-v2", M.echo)
    assert r["ok"] and r["matches_declared"] is None
    m = M.R.get("mac:hf:mlx-community/parakeet-tdt-0.6b-v2")
    assert m["state"] == "active" and m["fields"]["checksum"]["value"]["files"] == 2 and "no trustworthy declared digest" in m["fields"]["checksum"]["value"]["integrity"]
    assert not any(e["event"] == "models.checksum_mismatch" for e in M.audit.tail(10))


def test_the_hf_tree_digest_is_stable_and_notices_a_change(M):
    snap = make_hf(M)
    M.D.hf(M.echo)
    first = M.V.verify("mac:hf:mlx-community/parakeet-tdt-0.6b-v2", M.echo)["sha256"]
    assert M.V.verify("mac:hf:mlx-community/parakeet-tdt-0.6b-v2", M.echo)["sha256"] == first
    (snap.parent.parent / "blobs" / sha(b"safetensors " * 100)).write_bytes(b"changed")
    assert M.V.verify("mac:hf:mlx-community/parakeet-tdt-0.6b-v2", M.echo)["sha256"] != first


def test_tower_and_cloud_cannot_be_hashed_from_here(M):
    M.D.tower(tower_models())
    M.D.cloud(M.echo)
    assert "Tower-side" in M.V.verify("tower:llama.cpp-vulkan:gemma-4-12B-it-Q4_K_M.gguf", M.echo)["why"] and "no local artifact" in M.V.verify("cloud:claude:sonnet", M.echo)["why"]


def test_the_size_guard(M):
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    assert "raise max_gb" in M.V.verify("mac:ollama:qwen3.5:9b-q4_K_M", M.echo, M.oroot, max_gb=0.0000001)["why"]


def test_verify_all_skips_retired_and_reports_each(M):
    M.D.ollama(fake_fetch(), M.echo, M.oroot)
    M.R.set_state("mac:ollama:llama3.1:8b", "retired", "owner", "old")
    out = M.V.verify_all("mac", root=M.echo, ollama_root=M.oroot)
    assert out["mac:ollama:llama3.1:8b"]["ok"] is None and out["mac:ollama:qwen3.5:9b-q4_K_M"]["ok"] is True and out["mac:ollama:nomic-embed-text:latest"]["ok"] is True


# ---------- it changes nothing in Echo ----------
def test_discovery_and_verification_change_no_file_and_no_configuration(M):
    make_hf(M)
    before = {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in M.echo.rglob("*") if p.is_file() and not p.is_symlink()}
    before |= {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in M.oroot.rglob("*") if p.is_file()}
    M.D.discover_all(fetch=fake_fetch(), root=M.echo, ollama_root=M.oroot, models_fn=tower_models())
    M.V.verify_all("mac", root=M.echo, ollama_root=M.oroot)
    after = {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in M.echo.rglob("*") if p.is_file() and not p.is_symlink()}
    after |= {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in M.oroot.rglob("*") if p.is_file()}
    assert after == before


def test_no_code_path_loads_unloads_or_edits(M):
    root = Path(__file__).resolve().parents[1] / "evolve" / "models"
    for f in ("discover.py", "verify.py"):
        src = (root / f).read_text().split('"""', 2)[2]
        for bad in ("keep_alive", "/api/generate", "/api/chat", "/api/pull", "/api/delete", "/api/create", "unlink(", "write_text", "write_bytes", "rmtree", "os.remove", "subprocess", "echo.yaml\", \"w"):
            assert bad not in src, (f, bad)
    assert "METHOD" not in (root / "discover.py").read_text() and all("POST" not in l or "/api/show" in l for l in (root / "discover.py").read_text().splitlines() if "fetch(\"POST\"" in l)


@pytest.mark.skipif(not (Path(__file__).resolve().parents[1] / "models").is_dir(), reason="no model folders here")
def test_real_models_smoke(M):
    real = Path(__file__).resolve().parents[1]
    out = M.D.discover_all(root=real)
    assert out["models"]["models"] >= 1 and out["onnx"]["ok"]
    if out["ollama"]["ok"]:
        q = [m for m in M.R.list_(where="mac") if m["id"].startswith("mac:ollama:")]
        assert all(m["fields"]["parent"]["status"] == "unknown" for m in q)                           # no ancestry is ever invented


# ---------- local weight folders and empty caches (found on the real Mac: LivePortrait's cache folder is empty, its weights are in a folder) ----------
def make_weights(M):
    d = M.echo / "animate" / "pretrained_weights" / "liveportrait"
    (d / "base_models").mkdir(parents=True)
    (d / "landmark.onnx").write_bytes(b"landmarks" * 10)
    (d / "base_models" / "warp.pth").write_bytes(b"warp" * 10)
    (M.echo / "animate" / "pretrained_weights" / ".cache" / "huggingface").mkdir(parents=True)
    (M.echo / "animate" / "pretrained_weights" / ".cache" / "huggingface" / "CACHEDIR.TAG").write_text("tag")
    return d


def test_local_weight_folders_are_registered_with_an_estimated_upstream(M):
    make_weights(M)
    r = M.D.folders(M.echo)
    assert r["ids"] == ["mac:dir:animate/pretrained_weights/liveportrait"]
    m = M.R.get(r["ids"][0])
    assert m["state"] == "active" and m["fields"]["artifact_id"]["value"] == {"files": 2} and m["fields"]["hardware"]["status"] == "verified"
    assert m["fields"]["source"]["status"] == "estimated" and m["fields"]["parent"]["value"] == ["KlingTeam/LivePortrait"] and m["fields"]["parent"]["status"] == "estimated"
    assert M.D.folders(M.tmp / "nowhere")["ids"] == []                                                       # a missing folder registers nothing


def test_a_folder_tree_digest_ignores_cache_files_and_notices_a_change(M):
    d = make_weights(M)
    M.D.folders(M.echo)
    mid = "mac:dir:animate/pretrained_weights/liveportrait"
    first = M.V.verify(mid, M.echo)
    assert first["ok"] and first["matches_declared"] is None and M.R.get(mid)["fields"]["checksum"]["value"]["files"] == 2
    (M.echo / "animate" / "pretrained_weights" / "liveportrait" / ".cache").mkdir(exist_ok=True)
    (d / ".cache" / "junk").write_text("x")
    assert M.V.verify(mid, M.echo)["sha256"] == first["sha256"]                                              # a cache file inside the folder does not change the digest
    (d / "landmark.onnx").write_bytes(b"changed")
    assert M.V.verify(mid, M.echo)["sha256"] != first["sha256"]
    assert M.V.verify("mac:dir:nope", M.echo)["why"] == "no such model"


def test_an_empty_hf_cache_folder_is_dormant_and_says_so(M):
    d = M.echo / "models" / "hf" / "hub" / "models--KlingTeam--LivePortrait"
    (d / "snapshots").mkdir(parents=True)
    M.D.hf(M.echo)
    m = M.R.get("mac:hf:KlingTeam/LivePortrait")
    assert m["state"] == "dormant" and m["fields"]["limitations"]["value"] == "the cache folder is empty: the weights are not here"
    r = M.V.verify("mac:hf:KlingTeam/LivePortrait", M.echo)
    assert r["ok"] is None and r["why"].startswith("no snapshot found")                                      # nothing to hash is "skipped", not "failed"
