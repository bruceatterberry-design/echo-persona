"""The module inventory, stated honestly. status: not_built | foundation | operational. A module becomes `operational` only when its
functional tests exist and pass (never because it starts). `reuses` names the existing Echo component it must integrate with."""
from __future__ import annotations

MODULES = [
    {"id": "foundation", "name": "Foundation (config, audit, PIN, gate, store)", "stage": 1, "status": "foundation", "where": "local", "reuses": []},
    {"id": "security", "name": "Security supervisor", "stage": 7, "status": "foundation", "where": "local",
     "reuses": ["core/permissions.py", "plugin sandbox", "Dream Bridge crypto"],
     "note": "Built: separate supervisor process (detects modification, deletion, loosened permissions, broken audit chain, bypassed suspension; trips: suspend, kill workers, lockdown, evidence, notify), fail-closed heartbeat, PIN recovery, approved test window. Not built: detection of READS (needs a root-level monitor), per-module OS user, encrypted-at-rest secrets."},
    {"id": "models", "name": "Model Lineage Registry", "stage": 10, "status": "foundation", "where": "local", "reuses": ["config/echo.yaml (read only)", "core/towerstatus.py", "Ollama manifests (read only)"],
     "note": "Built (10A.1, tested, not live): registry with provenance on every field (verified / estimated / unknown), read-only discovery of Ollama, Hugging Face, ONNX, Tower and cloud models, on-request checksum verification (integrity, not origin). Ancestry is never invented. Built (10A.2): lineage edges (estimated with a source; verified only by a declared parent hash matching a verified checksum; no cycles, ancestry never invented) and generation associations as DRAFT records (a model change never creates a generation; isolated models are never carried forward; snapshots hold references, not weights). Tower VRAM budget now the lowest of configured, bridge and GPU total. Built (10A.3): roles observed from Echo's own configuration with fallbacks (a manual rollback is never chosen automatically), task-dependent model selection that respects state, capabilities, integrity, the Mac's slot, the Tower budget and hosted budgets, a consultation plan that uses several models only when justified, conflict detection, and the orchestrator's role table and reviewer independence (by model family) linked to the registry. Not built: residency planner, candidate evaluation, migration and PIN-gated promotion, security gate, dashboard view."},
    {"id": "orchestrator", "name": "Cognitive orchestrator", "stage": 3, "status": "foundation", "where": "local", "reuses": ["core/executive.py", "core/controller.py", "core/sched.py", "core/state.py", "core/workspace.py"],
     "note": "Built (steps 2.1-2.6a, tested, not live): module registry with operating states, dependency map, health; read-only resource budget and placement (Mac / Tower 10 GB / deferred); task engine (paused by default: priorities, decomposition, timeouts, yield to conversation, restart safety, evaluation); shared task workspace (claim classes, the owner/the loved one separation); System 1/System 2 reasoning for Evolve tasks (calibration, escalation, independent evaluator, contradiction check, privacy and budget guards); feedback loop (expected vs actual, ineffective-reasoning and knowledge-gap detection, PIN-gated proposals); read-only Orchestrator dashboard data and plugin screen (needs core restart and plugin push to be seen). Not built: dashboard controls (guarded control.py), scheduling/ticking of the engine, reply-path integration (needs approval)."},
    {"id": "memory", "name": "Unified memory extensions", "stage": 2, "status": "foundation", "where": "local", "reuses": ["memory/store.py", "memory/context.py"],
     "note": "Built: read-only working-memory snapshot (evolve/working.py); Stage 3: derived ownership with unknown = nobody, unified read-only view, PIN-approved sharing rules, retention dry run, redundancy report, reflective memory (Echo Evolve's own insights: cited evidence, never above inferred, PIN review, no path into Echo's memory). procedural statistics (measured success, cost and trend of Echo's conversation procedures, Evolve task kinds and reply rules; report only, never promotes). entity-resolution proposals (PIN-gated, nothing ever merged). Not built: dashboard/plugin screens for the memory layer, application of any retention policy."},
    {"id": "graph", "name": "Knowledge graph engine", "stage": 2, "status": "foundation", "where": "local", "reuses": ["memory/entities.py", "memory/dreamlinks.py", "memory/conflicts.py"],
     "note": "Built: read-only query layer with claim classes, provenance, traversal, contradiction reporting. Not built: ingesting new discoveries, temporal edges, semantic-similarity links."},
    {"id": "metacog", "name": "Metacognitive monitor", "stage": 3, "status": "foundation", "where": "local", "reuses": ["core/metacog.py", "core/longterm.py", "core/development.py"],
     "note": "Built: repetition, filler-opener, verbosity, repeated-question and latency measures with a frozen baseline and proposals. Not built: topic-transition and missed-question measures, retrieval-error and reasoning-failure checks, automatic scheduling."},
    {"id": "dialogue", "name": "Dialogue state manager", "stage": 3, "status": "foundation", "where": "local", "reuses": ["core/dialogue.py (EDIM)", "core/state.py", "core/goals.py"],
     "note": "EDIM (existing, live) is the dialogue state. Added here: the PIN-gated approval of suggested changes. Not built: durable unresolved questions."},
    {"id": "social", "name": "AI social network", "stage": 4, "status": "foundation", "where": "cloud", "reuses": ["core/claude_helper.py"],
     "note": "Built: adapter interface, guards, budgets, 9-step workflow; tested with fake agents. Only the local Ollama adapter has run against a real service. OpenAI/Gemini/peer (Peer) adapters are untested against the real services; no provider is enabled; no inbound invitation listener."},
    {"id": "curiosity", "name": "Curiosity and motivation", "stage": 5, "status": "foundation", "where": "local", "reuses": ["memory/curiosity.py", "memory/gaps.py", "memory/dreamq.py", "core/initiative.py"],
     "note": "Built: persistent research queue (priorities, cap, daily budget, quiet hours, guarded). Not built: Echo raising findings in conversation by himself, automatic question generation beyond discussion follow-ups; nothing runs on a schedule."},
    {"id": "dream", "name": "Dream Machine integration", "stage": 5, "status": "foundation", "where": "tower", "reuses": ["dream_bridge", "core/towerstatus.py", "memory/dreamq.py"],
     "note": "Built (Mac): courier with offline queue, identity check, reconcile-by-id, result cleaning. Tower side: see STAGE5_REPORT. Tasks other than hypothesize and analyze_discussion not built."},
    {"id": "optimizer", "name": "Self-optimization", "stage": 6, "status": "foundation", "where": "local", "reuses": ["scripts/baseline.py", "core/daydream_train.py", "core/lora_gguf.py"],
     "note": "Built: bottleneck diagnosis from real turn records, sandboxed experiments with a verdict rule, proposals with PIN approval, patch preparation in an isolated copy, snapshots + rollback, bounded auto-tuning of 2 settings, dependency intake (no install), LoRA gate (records authorisation only). Not built: applying changes to Echo's reply path (no hook exists, by design), a real patch generated by Echo, a real dependency download."},
]
VIEWS = ["Cognitive Development", "Social Network", "Memory and Knowledge", "Conversation Intelligence", "Curiosity and Dreams", "Performance", "Security", "Configuration"]


def inventory() -> list[dict]:
    out = [dict(m) for m in MODULES]
    try:                                                    # the evidence ledger (evolve/operational.py): `operational` only while declared AND every criterion passes
        from . import operational
        eff = operational.effective()
        for m in out:
            e = eff.get(m["id"])
            if e:
                m["status"] = e["status"]
                if e["status"] == "foundation":
                    m["note"] = (m.get("note", "") + " Declared operational earlier, but these checks fail now: " + ", ".join(e["failing"]) + ".").strip()
    except Exception:  # noqa: BLE001
        pass
    return out
