"""Prepare code patches in ISOLATION (brief section 7: "generate code proposals, prepare patches"). A patch is tried in a throw-away git worktree of the current commit:
applied, then ONLY allow-listed test files are run there. Production files are never touched by prepare(). Patches that touch protected paths (the security supervisor, PIN,
gate, audit, paths, authentication, permissions, secrets, launch agents, config, the core reasoning/LLM files) are refused outright. apply() puts an APPROVED, prepared patch
on the real tree: needs the PIN, takes a snapshot first, re-checks that the patch still applies, and can be undone with `git apply -R` (the patch file is kept)."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import time

from . import audit, paths, pin, snapshots, store

PROTECTED = ("evolve/pin.py", "evolve/gate.py", "evolve/audit.py", "evolve/paths.py", "evolve/snapshots.py", "evolve/patches.py", "evolve/tunables.py", "evolve/control.py",
             "evolve/social/guard.py", "evolve/social/net.py", "evolve/routes.py", "core/permissions.py", "core/privacy.py", "core/llm.py", "core/claude_helper.py",
             "core/plugin_runner.py", "core/plugins.py", "scripts/", "config/", "data/", "personality/", "dream_bridge/", "evolve/exp_runner.py", "evolve/experiment.py")
TEST_RE = re.compile(r"^tests/test_[a-z0-9_]+\.py$")


def touched(diff: str) -> list[str]:
    return sorted({m.group(1) for m in re.finditer(r"^(?:\+\+\+|---) (?:a/|b/)?(\S+)", diff, re.M) if m.group(1) != "/dev/null"})


def check_paths(files: list[str]) -> str | None:
    for f in files:
        if f.startswith("/") or ".." in f.split("/"):
            return f"unsafe path {f}"
        if any(f == p or f.startswith(p) for p in PROTECTED):
            return f"{f} is protected: Echo Evolve may not change it"
    return None


def _run(args, cwd, timeout=120):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "HOME": str(cwd), "LANG": "en_US.UTF-8"})


def prepare(proposal_id: int, diff: str, tests: list[str], root=None) -> dict:
    root = root or paths.ROOT
    files = touched(diff)
    if not files:
        return {"ok": False, "why": "empty or unreadable diff"}
    if (why := check_paths(files)):
        audit.log("patch.refused", proposal=proposal_id, why=why[:100])
        return {"ok": False, "why": why}
    bad = [t for t in tests if not TEST_RE.match(t)]
    if bad:
        return {"ok": False, "why": f"only tests/test_*.py files may be run, not {bad[0]}"}
    pdir = paths.DATA / "patches"
    pdir.mkdir(parents=True, exist_ok=True)
    patch = pdir / f"{proposal_id}.patch"
    patch.write_text(diff)
    wt = pdir / f"wt-{proposal_id}-{int(time.time())}"
    rep = {"ok": False, "files": files, "tests": tests}
    try:
        r = _run(["git", "-C", str(root), "worktree", "add", "--detach", str(wt), "HEAD"], str(root))
        if r.returncode:
            return {"ok": False, "why": "could not make an isolated copy: " + r.stderr.strip()[:150]}
        a = _run(["git", "apply", "--whitespace=nowarn", str(patch)], str(wt))
        if a.returncode:
            return rep | {"why": "patch does not apply: " + a.stderr.strip()[:200]}
        results = {}
        for t in tests:
            p = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", t, "--tb=line"], str(wt), timeout=180)
            results[t] = {"passed": p.returncode == 0, "tail": (p.stdout.strip().splitlines() or [""])[-1][:160]}
        rep |= {"ok": True, "applied_in_copy": True, "test_results": results, "all_pass": all(v["passed"] for v in results.values()) and bool(results)}
    except subprocess.TimeoutExpired:
        rep |= {"why": "tests timed out"}
    finally:
        _run(["git", "-C", str(root), "worktree", "remove", "--force", str(wt)], str(root))
        shutil.rmtree(wt, ignore_errors=True)
    with store.conn() as c:
        c.execute("UPDATE proposals SET files=?, benchmark=? WHERE id=?", (__import__("json").dumps(files), __import__("json").dumps(rep), proposal_id))
    audit.log("patch.prepared", proposal=proposal_id, files=len(files), all_pass=rep.get("all_pass"))
    return rep


def apply(proposal_id: int, pin_code: str, root=None) -> dict:
    root = root or paths.ROOT
    if not pin.verify(pin_code):
        return {"ok": False, "why": "pin refused"}
    with store.conn() as c:
        p = c.execute("SELECT status, benchmark FROM proposals WHERE id=?", (proposal_id,)).fetchone()
    patch = paths.DATA / "patches" / f"{proposal_id}.patch"
    if not p or p["status"] != "approved" or not patch.exists():
        return {"ok": False, "why": "needs an approved proposal with a prepared patch"}
    try:
        bench = __import__("json").loads(p["benchmark"] or "{}")
    except ValueError:
        bench = {}
    if not bench.get("all_pass"):
        return {"ok": False, "why": "the prepared patch's tests did not all pass"}
    if (why := check_paths(touched(patch.read_text()))):
        return {"ok": False, "why": why}
    c = _run(["git", "-C", str(root), "apply", "--check", str(patch)], str(root))
    if c.returncode:
        return {"ok": False, "why": "no longer applies to the current code: " + c.stderr.strip()[:150]}
    snap = snapshots.create(f"before-patch-{proposal_id}", with_memory=False)
    a = _run(["git", "-C", str(root), "apply", "--whitespace=nowarn", str(patch)], str(root))
    if a.returncode:
        return {"ok": False, "why": a.stderr.strip()[:150]}
    with store.conn() as cn:
        cn.execute("UPDATE proposals SET status='applied' WHERE id=?", (proposal_id,))
    audit.log("patch.applied", actor="owner", proposal=proposal_id, snapshot=snap["id"])
    return {"ok": True, "snapshot": snap["id"], "undo": f"git apply -R {patch}", "note": "restart Echo's core to load it"}
