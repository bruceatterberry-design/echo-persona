"""python -m evolve status | convo [--propose] | convo-baseline | queue [add "question" [priority]] | dream-sync | timer-tick | tower-trust | perf [--propose] | snapshot [label] | snapshots | snapshot-restore <id> (PIN on stdin) | tunables | tunable-revert <id> | lora | proposals | decide <id> approve|reject (PIN on stdin) | suspend <reason> | resume (PIN on stdin) | pin-set (new PIN on stdin; old PIN on the 2nd line when changing) | models-discover | models-list [where] [state] | models-show <id> | models-verify <id>|--all [where] | models-history <id> | models-observe-roles | models-roles | models-resolve <role> [--vram N] [--local-only] | models-plan [--stakes high] [--confidence X] [--contradictions N] [--local-only] | models-residency <role> | models-eval-add <file> | models-eval-run <model_id> <set> [note] | models-eval-sets | models-eval-runs [model] | models-eval-compare <baseline_run> <candidate_run> | models-promote <role> <model> <baseline_run> <candidate_run> <reason...> | models-migrations [status] | models-promote-approve <id> (PIN on stdin) | models-promote-reject <id> <reason...> | models-rollback <id> <reason...> (PIN on stdin) | models-production-ok <id>|--all | models-devices | models-edge <child> <relation> <parent> <source...> | models-edge-retract <id> <reason...> | models-lineage <id> | models-gen-draft <n> <label...> | models-gen-add <n> <model> <action> [--replaces <id>] [reason...] | models-gen-carry <n> | models-gen-show <n> | models-gen-diff <a> <b> | models-gen-snapshot <n> | resolve-candidates [owner|loved_one] [--all] | resolve-propose | resolve-decisions | proc-report [days] [owner|loved_one] | proc-snapshot | proc-trend | reflect-list [status] | reflect-generate | reflect-consolidate | reflect-review <id> keep|reject (PIN on stdin) | share-candidates | share-list [status] | share-request <item> <owner|loved_one|both> [reason] | share-decide <id[,id...]> approve|reject (PIN on stdin) | share-revoke <id> (PIN on stdin) | ops status|verify|attest|declare|withdraw | peer status|on|off|approve <id>|reject <id> | orch [modules|resources|probe|place '<json>'|tasks|submit <kind> <title>|tick|engine on|off|cancel <id>|feedback [--propose]|gaps|gap-queue <id>|dismiss <id>] | audit"""
from __future__ import annotations

import json
import sys

from . import audit, gate, pin, status


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "status":
        print(json.dumps(status.build(), indent=2, default=str))
    elif cmd == "suspend":
        gate.suspend(" ".join(argv[1:]) or "manual", by="owner")
        print("suspended")
    elif cmd == "resume":
        ok = gate.resume(sys.stdin.readline().strip())
        print("resumed" if ok else "refused")
        return 0 if ok else 1
    elif cmd == "pin-set":
        lines = sys.stdin.read().split("\n")
        ok = pin.set_pin(lines[0].strip(), (lines[1].strip() if len(lines) > 1 and lines[1].strip() else None))
        print("PIN set" if ok else "refused")
        return 0 if ok else 1
    elif cmd == "convo":
        from . import convo
        print(json.dumps(convo.report(make_proposals="--propose" in argv), indent=1))
    elif cmd == "convo-baseline":
        from . import convo
        print(json.dumps(convo.freeze_baseline()))
    elif cmd == "proposals":
        from . import store
        print(json.dumps(store.proposals(None), indent=1))
    elif cmd == "decide" and len(argv) == 3 and argv[1].isdigit() and argv[2] in ("approve", "reject"):
        from . import proposals
        r = proposals.decide(int(argv[1]), argv[2] == "approve", sys.stdin.readline().strip())
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "queue":
        from . import curiosity
        if len(argv) >= 3 and argv[1] == "add":
            print(json.dumps(curiosity.enqueue(argv[2], origin="owner", priority=int(argv[3]) if len(argv) > 3 and argv[3].isdigit() else 5)))
        else:
            print(json.dumps(curiosity.summary(), indent=1))
    elif cmd == "dream-sync":
        from . import dream
        print(json.dumps(dream.sync(), indent=1))
    elif cmd == "tower-trust":
        from . import dream
        r = dream.trust_current()
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "turn-checks":        # Phase 7: run the metacognitive turn checks now (counts only; the orchestrator also runs them daily)
        from .orchestrator import turn_checks
        print(json.dumps(turn_checks.snapshot(), indent=1))
    elif cmd == "ops":
        from . import operational
        sub = argv[1] if len(argv) > 1 else "status"
        mod = argv[2] if len(argv) > 2 else None
        if sub == "status":
            for m, v in operational.summary().items():
                print(f"{m}: {v['met']}/{v['total']} checks pass; effective={v['effective']}" + ("" if not v["failing"] else " (failing: " + ", ".join(v["failing"]) + ")"))
                if mod in (m, "-v"):
                    for k in v["criteria"]:
                        print(f"   [{'x' if k['ok'] else ' '}] {k['text']} ({k['who']}): {k['evidence']}")
        elif sub == "verify" and mod:
            print(json.dumps([operational.verify(m) | {"module": m} for m in (list(operational.TESTS) if mod == "all" else [mod])], indent=1))
        elif sub == "retract" and mod and len(argv) > 3:         # PIN on stdin
            print(json.dumps(operational.retract(mod, argv[3], sys.stdin.readline().strip())))
        elif sub in ("attest", "declare", "withdraw") and mod:      # PIN on stdin
            p = sys.stdin.readline().strip()
            r = operational.attest(mod, argv[3], " ".join(argv[4:]), p) if sub == "attest" and len(argv) > 3 else operational.declare(mod, p) if sub == "declare" else operational.withdraw(mod, p) if sub == "withdraw" else {"ok": False, "why": "usage"}
            print(json.dumps(r))
        else:
            print("usage: ops status [module|-v] | verify <module|all> | attest <module> <key> [note] (PIN on stdin) | retract <module> <key> (PIN on stdin) | declare <module> (PIN on stdin) | withdraw <module> (PIN on stdin)")
            return 2
    elif cmd == "peer":
        from . import peer
        sub = argv[1] if len(argv) > 1 else "status"
        if sub in ("on", "off"):
            print(json.dumps(peer.set_enabled(sub == "on", "owner")))
        elif sub == "status":
            print(json.dumps(peer.summary(), indent=1))
        elif sub == "approve" and len(argv) > 2:         # PIN on stdin
            print(json.dumps(peer.decide(int(argv[2]), True, sys.stdin.readline().strip(), peer.default_carrier())))
        elif sub == "reject" and len(argv) > 2:
            print(json.dumps(peer.decide(int(argv[2]), False, sys.stdin.readline().strip(), peer.default_carrier())))
        else:
            print("usage: peer status | on | off | approve <id> (PIN on stdin) | reject <id> (PIN on stdin)")
            return 2
    elif cmd == "timer-tick":
        from . import timer
        r = timer.tick_if_due()
        try:
            from .orchestrator import schedule           # step 2.7: ticks the task engine only when the owner has switched it on
            r = r | {"orchestrator": schedule.run()}
        except Exception:  # noqa: BLE001
            pass
        try:
            from . import peer                         # does nothing while switched off (the default) or without a connected carrier
            rr = peer.poll(peer.default_carrier())
            if rr.get("ran"):
                r = r | {"peer": rr}
        except Exception:  # noqa: BLE001
            pass
        print(json.dumps({k: v for k, v in r.items() if k != "report"}))
    elif cmd == "perf":
        from . import perf, proposals
        d = perf.diagnose(perf.load(14))
        if "--propose" in argv:
            from . import store
            with store.conn() as c:
                ex = [{"name": r["name"], "verdict": r["verdict"], **{k: json.loads(r["report"]).get(k) for k in ("median_gain", "agreement", "baseline", "candidate", "cases")}}
                      for r in c.execute("SELECT * FROM experiments WHERE name NOT IN ('fast','bad','spy','same','wrong','crash','broken') ORDER BY id DESC LIMIT 3")]
            d["proposals_created"] = [i for i in (proposals.add(p) for p in perf.proposals_from(d, ex)) if i]
        print(json.dumps(d, indent=1))
    elif cmd == "snapshot":
        from . import snapshots
        print(json.dumps(snapshots.create(" ".join(argv[1:]) or "manual", with_memory=True), indent=1))
    elif cmd == "snapshots":
        from . import snapshots
        print(json.dumps(snapshots.list_(), indent=1))
    elif cmd == "snapshot-restore" and len(argv) >= 2:
        from . import snapshots
        r = snapshots.restore(argv[1], sys.stdin.readline().strip(), tuple(argv[2:]) or ("config",))
        print(json.dumps(r, indent=1))
        return 0 if r["ok"] else 1
    elif cmd == "tunables":
        from . import tunables
        print(json.dumps({"allowed": {k: {x: v[x] for x in ("min", "max", "why")} for k, v in tunables.REGISTRY.items()}, "history": tunables.history()}, indent=1))
    elif cmd == "tunable-revert" and len(argv) == 2 and argv[1].isdigit():
        from . import tunables
        print(json.dumps(tunables.revert(int(argv[1]))))
    elif cmd == "lora":
        from . import lora
        print(json.dumps(lora.status(), indent=1))
    elif cmd == "supervisor":
        from . import supervisor
        supervisor.run_forever()
    elif cmd == "security-status":
        from . import protected, supervisor
        print(json.dumps(supervisor.status() | {"violations_now": protected.diff()}, indent=1))
    elif cmd == "security-rebaseline":
        from . import pin, protected
        if not pin.verify(sys.stdin.readline().strip()):
            print("refused")
            return 1
        protected.record("re-baseline approved by the owner")
        print("baseline updated")
    elif cmd == "security-test":
        from . import supervisor
        r = supervisor.start_security_test(sys.stdin.readline().strip())
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "connect" and len(argv) >= 2:
        from . import connect
        print(json.dumps(connect.related(" ".join(argv[1:])), indent=1))
    elif cmd == "candidates":
        from . import store
        with store.conn() as c:
            print(json.dumps([{k: r[k] for k in ("id", "text", "trust", "status")} for r in c.execute("SELECT * FROM candidates ORDER BY id DESC LIMIT 20")], indent=1))
    elif cmd in ("accept", "reject") and len(argv) == 2 and argv[1].isdigit():
        import httpx
        r = httpx.post(f"http://127.0.0.1:8765/api/evolve/candidates/{argv[1]}/decide", headers={"x-echo-admin": "1"}, json={"accept": cmd == "accept", "pin": sys.stdin.readline().strip()}, timeout=20)
        print(r.text)
        return 0 if r.status_code == 200 else 1
    elif cmd == "lesson-suggest":
        from . import convo, lessons, proposals
        turns, timings = convo.load(200)
        ps = lessons.suggest(convo.measure(turns, timings))
        print(json.dumps({"suggested": [p["title"] for p in ps], "created": [i for i in (proposals.add(p) for p in ps) if i]} if "--propose" in argv else {"suggested": [p["title"] for p in ps]}, indent=1))
    elif cmd == "models-discover":
        from .models import discover
        print(json.dumps(discover.discover_all(), indent=1, default=str))
    elif cmd == "models-list":
        from .models import registry
        rows = registry.list_(argv[1] if len(argv) > 1 and argv[1] in registry.WHERE else None, argv[2] if len(argv) > 2 else (argv[1] if len(argv) > 1 and argv[1] in registry.STATES else None))
        print(json.dumps([{"id": m["id"], "state": m["state"], "kind": f"{m['kind']} ({m['kind_status']})", "engine": m["engine"], "completeness": registry.completeness(m["id"]), "last_verified": m["last_verified"]} for m in rows], indent=1))
    elif cmd == "models-show" and len(argv) == 2:
        from .models import registry
        print(json.dumps(registry.get(argv[1]), indent=1, default=str))
    elif cmd == "models-verify" and len(argv) >= 2:
        from .models import verify
        print(json.dumps(verify.verify_all(argv[2] if len(argv) > 2 else "mac") if argv[1] == "--all" else verify.verify(argv[1]), indent=1))
    elif cmd == "models-history" and len(argv) == 2:
        from .models import registry
        print(json.dumps(registry.history(argv[1]), indent=1))
    elif cmd == "models-edge" and len(argv) >= 5:
        from .models import lineage
        r = lineage.add_estimated(argv[1], argv[2], argv[3], " ".join(argv[4:]), by="owner")
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "models-edge-retract" and len(argv) >= 3 and argv[1].isdigit():
        from .models import lineage
        r = lineage.retract(int(argv[1]), "owner", " ".join(argv[2:]))
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "models-lineage" and len(argv) == 2:
        from .models import lineage
        print(json.dumps(lineage.lineage(argv[1]), indent=1))
    elif cmd == "models-gen-draft" and len(argv) >= 3 and argv[1].isdigit():
        from .models import generations
        r = generations.draft(int(argv[1]), " ".join(argv[2:]), by="owner")
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "models-gen-add" and len(argv) >= 4 and argv[1].isdigit():
        from .models import generations
        rest, replaces = argv[4:], None
        if "--replaces" in rest and rest.index("--replaces") + 1 < len(rest):
            i = rest.index("--replaces")
            replaces = rest[i + 1]
            rest = rest[:i] + rest[i + 2:]
        r = generations.associate(int(argv[1]), argv[2], argv[3], " ".join(rest), replaces=replaces, by="owner")
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "models-gen-carry" and len(argv) == 2 and argv[1].isdigit():
        from .models import generations
        print(json.dumps(generations.carry_forward(int(argv[1]), by="owner"), indent=1))
    elif cmd == "models-gen-show" and len(argv) == 2 and argv[1].isdigit():
        from .models import generations
        print(json.dumps(generations.show(int(argv[1])), indent=1, default=str))
    elif cmd == "models-gen-diff" and len(argv) == 3 and argv[1].isdigit() and argv[2].isdigit():
        from .models import generations
        print(json.dumps(generations.diff(int(argv[1]), int(argv[2])), indent=1))
    elif cmd == "models-gen-snapshot" and len(argv) == 2 and argv[1].isdigit():
        from .models import generations
        r = generations.snapshot(int(argv[1]), by="owner")
        print(json.dumps({**r, "snapshot": generations.get_snapshot(int(argv[1]))} if r["ok"] else r, indent=1))
        return 0 if r["ok"] else 1
    elif cmd in ("models-observe-roles", "models-roles", "models-resolve", "models-plan"):
        from .models import roles
        if cmd == "models-observe-roles":
            print(json.dumps(roles.observe(), indent=1))
        elif cmd == "models-roles":
            print(json.dumps(roles.table(), indent=1))
        else:
            from .orchestrator import reason, resources
            snap = resources.snapshot()
            b = resources.budget(snap)
            prov = reason.default_providers()
            run = reason.Run(prov, reason.config.load())
            usable = lambda mid: run.usable(mid.split(":")[1], "")        # noqa: E731  (a hosted model: enabled, configured and within its daily budget)
            flag = lambda name, default=None: (argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default)   # noqa: E731
            if cmd == "models-resolve" and len(argv) >= 2:
                needs = {"vram_gb": float(flag("--vram"))} if flag("--vram") else {}
                print(json.dumps(roles.resolve(argv[1], needs, b, usable, local_only="--local-only" in argv), indent=1))
            elif cmd == "models-plan":
                conf = flag("--confidence")
                print(json.dumps(roles.consult_plan(flag("--stakes", "normal"), float(conf) if conf else None, int(flag("--contradictions", "0")), "--local-only" in argv, b, usable), indent=1))
            else:
                print("usage: models-resolve <role> [--vram N] [--local-only] | models-plan [--stakes high] [--confidence X] [--contradictions N] [--local-only]")
                return 2
    elif cmd == "models-residency" and len(argv) >= 2:
        from .models import residency
        from .orchestrator import resources
        snap = resources.snapshot()
        print(json.dumps(residency.plan_for_role(argv[1], snap, resources.budget(snap)), indent=1))
    elif cmd == "models-eval-add" and len(argv) >= 2:
        from .models import evaluation
        print(json.dumps(evaluation.load_set_file(argv[1])))
    elif cmd == "models-eval-run" and len(argv) >= 3:
        from .models import evaluation
        from .orchestrator import resources
        sch = resources.p_scheduler()
        if not sch.get("reachable") or sch.get("background") != "allowed" or sch.get("running"):
            print(json.dumps({"ok": False, "why": "Echo is busy or the core is not answering; not starting an evaluation now (" + str(sch.get("reason") or sch.get("why") or "background work running") + ")"}))
            return 1
        r = evaluation.run(argv[1], argv[2], evaluation.local_ollama_runner(), note=" ".join(argv[3:]))
        print(json.dumps(r))
        return 0 if r.get("ok") else 1
    elif cmd in ("models-eval-sets", "models-eval-runs", "models-eval-compare"):
        from .models import evaluation as E
        if cmd == "models-eval-sets":
            from . import store
            with store.conn() as c:
                E._conn()
                print(json.dumps([dict(r) for r in c.execute("SELECT name, version, hash, note FROM eval_sets ORDER BY name, version")], indent=1))
        elif cmd == "models-eval-runs":
            print(json.dumps(E.runs(argv[1] if len(argv) > 1 else None), indent=1))
        elif len(argv) >= 3:
            print(json.dumps(E.compare(int(argv[1]), int(argv[2])), indent=1))
        else:
            print("usage: models-eval-compare <baseline_run> <candidate_run>")
            return 2
    elif cmd in ("models-promote", "models-migrations", "models-promote-approve", "models-promote-reject", "models-rollback"):
        from .models import migration as M
        if cmd == "models-migrations":
            print(json.dumps(M.list_(argv[1] if len(argv) > 1 else None), indent=1))
            return 0
        if cmd == "models-promote" and len(argv) >= 6:
            r = M.request(argv[1], argv[2], " ".join(argv[5:]), int(argv[3]), int(argv[4]), by="cli")
        elif cmd == "models-promote-approve" and len(argv) == 2 and argv[1].isdigit():
            r = M.approve(int(argv[1]), sys.stdin.readline().strip())
        elif cmd == "models-promote-reject" and len(argv) >= 3 and argv[1].isdigit():
            r = M.reject(int(argv[1]), " ".join(argv[2:]), by="cli")
        elif cmd == "models-rollback" and len(argv) >= 3 and argv[1].isdigit():
            r = M.rollback(int(argv[1]), " ".join(argv[2:]), sys.stdin.readline().strip())
        else:
            print("see the usage line at the top of evolve/__main__.py")
            return 2
        print(json.dumps(r, indent=1))
        return 0 if r["ok"] else 1
    elif cmd == "models-production-ok" and len(argv) >= 2:
        from .models import registry, security
        ids = [m["id"] for m in registry.list_()] if argv[1] == "--all" else [argv[1]]
        print(json.dumps([security.production_ok(i) for i in ids], indent=1))
    elif cmd == "models-devices":
        from .models import discover
        print(json.dumps(discover.devices(), indent=1))
    elif cmd == "resolve-candidates":
        from . import resolution
        r = resolution.find(argv[1] if len(argv) > 1 and argv[1] in ("owner", "loved_one") else "owner")
        if "--all" not in argv:
            r["candidates"] = [c for c in r["candidates"] if c["proposable"] or c["flags"]][:40]
        print(json.dumps(r, indent=1))
    elif cmd == "resolve-propose":
        from . import resolution
        print(json.dumps(resolution.propose(), indent=1))
    elif cmd == "resolve-decisions":
        from . import resolution
        print(json.dumps(resolution.decisions(), indent=1))
    elif cmd == "proc-report":
        from .orchestrator import procedures
        days = float(argv[1]) if len(argv) > 1 and argv[1].replace(".", "", 1).isdigit() else 30.0
        viewer = argv[-1] if argv[-1] in ("owner", "loved_one") else "owner"
        print(json.dumps(procedures.report(viewer, days), indent=1, default=str))
    elif cmd == "proc-snapshot":
        from .orchestrator import procedures
        print(json.dumps(procedures.snapshot()))
    elif cmd == "proc-trend":
        from .orchestrator import procedures
        print(json.dumps(procedures.trends(), indent=1))
    elif cmd == "reflect-list":
        from .orchestrator import reflect
        print(json.dumps({"stats": reflect.stats(), "insights": reflect.list_(argv[1] if len(argv) > 1 else None)}, indent=1, default=str))
    elif cmd == "reflect-generate":
        from .orchestrator import reflect
        print(json.dumps({"generated": reflect.from_feedback(), "consolidated": reflect.consolidate(), "stats": reflect.stats()}, indent=1))
    elif cmd == "reflect-consolidate":
        from .orchestrator import reflect
        print(json.dumps(reflect.consolidate(), indent=1))
    elif cmd == "reflect-review" and len(argv) == 3 and argv[1].isdigit() and argv[2] in ("keep", "reject"):
        from .orchestrator import reflect
        r = reflect.review(int(argv[1]), argv[2] == "keep", sys.stdin.readline().strip())
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "share-candidates":
        from . import sharing
        print(json.dumps(sharing.candidates(), indent=1))
    elif cmd == "share-list":
        from . import sharing
        print(json.dumps(sharing.list_(argv[1] if len(argv) > 1 else None), indent=1))
    elif cmd == "share-request" and len(argv) >= 3:
        from . import sharing
        r = sharing.request(argv[1], argv[2], " ".join(argv[3:]), by="owner")
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "share-decide" and len(argv) == 3 and argv[2] in ("approve", "reject") and all(x.isdigit() for x in argv[1].split(",")):
        from . import sharing
        r = sharing.decide([int(x) for x in argv[1].split(",")], argv[2] == "approve", sys.stdin.readline().strip())
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "share-revoke" and len(argv) == 2 and argv[1].isdigit():
        from . import sharing
        r = sharing.revoke(int(argv[1]), sys.stdin.readline().strip())
        print(json.dumps(r))
        return 0 if r["ok"] else 1
    elif cmd == "orch":
        from .orchestrator import health, registry, resources
        sub = argv[1] if len(argv) > 1 else "modules"
        if sub == "resources":
            print(json.dumps(resources.current(), indent=1, default=str))
        elif sub == "probe":
            print(json.dumps(health.run_probes(), indent=1))
        elif sub in ("tasks", "submit", "tick", "engine", "cancel"):
            from .orchestrator import tasks
            if sub == "tasks":
                print(json.dumps(tasks.summary(), indent=1, default=str))
            elif sub == "submit" and len(argv) >= 4:
                print(json.dumps(tasks.submit(argv[2], " ".join(argv[3:]), origin="owner")))
            elif sub == "tick":
                print(json.dumps(tasks.tick(), indent=1, default=str))
            elif sub == "engine" and len(argv) >= 3 and argv[2] in ("on", "off"):
                print(json.dumps(tasks.set_engine(argv[2] == "on", "owner")))
            elif sub == "cancel" and len(argv) >= 3:
                print(json.dumps(tasks.cancel(int(argv[2]), "owner")))
            else:
                print("usage: orch tasks | submit <kind> <title> | tick | engine on|off | cancel <id>")
                return 2
        elif sub in ("feedback", "gaps", "gap-queue", "dismiss"):
            from .orchestrator import feedback
            if sub == "feedback":
                out = {"analysis": feedback.analyze()}
                if "--propose" in argv:
                    out["proposals"] = feedback.propose()
                out["report"] = feedback.report()
                print(json.dumps(out, indent=1, default=str))
            elif sub == "gaps":
                print(json.dumps(feedback.report()["gaps"], indent=1))
            elif sub == "gap-queue" and len(argv) >= 3:
                print(json.dumps(feedback.queue_gap(int(argv[2]), "owner")))
            elif sub == "dismiss" and len(argv) >= 3:
                print(json.dumps({"ok": feedback.dismiss(int(argv[2]), "owner")}))
            else:
                print("usage: orch feedback [--propose] | gaps | gap-queue <id> | dismiss <id>")
                return 2
        elif sub == "place":
            print(json.dumps(resources.place(json.loads(argv[2]) if len(argv) > 2 else {}, resources.current()["budget"]), indent=1))
        else:
            print(json.dumps(registry.snapshot(), indent=1, default=str))
    elif cmd == "audit":
        print(json.dumps(audit.verify()))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
