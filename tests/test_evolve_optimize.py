"""Echo Evolve Stage 6: diagnosis, sandboxed experiments, tunables, snapshots/rollback, patch preparation, dependency intake, LoRA gate."""
import hashlib
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def ev(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, config, deps, experiment, lora, patches, paths, perf, pin, proposals, snapshots, store, tunables
    return type("E", (), dict(audit=audit, config=config, deps=deps, experiment=experiment, lora=lora, patches=patches, paths=paths, perf=perf, pin=pin,
                              proposals=proposals, snapshots=snapshots, store=store, tunables=tunables, root=tmp_path))


def rec(first, prompt=5000, recall=10, speaker="owner", kind="chat", cache="fresh", ms=True, t=None):
    return {"route": "llm", "first_ms": first, "prompt_tokens": prompt, "recall_ms": recall, "meaning_search": ms, "speaker": speaker, "started": t or time.time(),
            "exec": {"kind": kind, "cache": cache}}


# ---------- diagnosis ----------
def test_diagnose_says_retrieval_is_not_the_bottleneck_when_data_says_so(ev):
    d = ev.perf.diagnose([rec(4000 + i * 10, recall=10) for i in range(60)])
    ids = [f["id"] for f in d["findings"]]
    assert "retrieval_not_bottleneck" in ids and d["retrieval_share_of_first_word"] < 0.01


def test_diagnose_finds_a_real_retrieval_bottleneck_and_prompt_reading(ev):
    slow_retrieval = [rec(3000 + 400 * (i % 5), prompt=3000 + 1000 * (i % 5), recall=2500 + 300 * (i % 5)) for i in range(60)]
    d = ev.perf.diagnose(slow_retrieval)
    assert d["retrieval_share_of_first_word"] > 0.5 and "retrieval_not_bottleneck" not in [f["id"] for f in d["findings"]]
    assert "prompt_reading" in [f["id"] for f in d["findings"]]            # first word tracks prompt size (r ~ 1)


def test_diagnose_finds_cold_paths_timeouts_and_slow_tail(ev):
    rs = [rec(4000) for _ in range(60)] + [rec(9000, cache="disturbed:summaries") for _ in range(10)] + [rec(20000, speaker="typed") for _ in range(12)]
    rs += [rec(4000, ms=False) for _ in range(3)]
    d = ev.perf.diagnose(rs)
    ids = [f["id"] for f in d["findings"]]
    assert any(i.startswith("cold_disturbed") for i in ids) and "meaning_search_timeouts" in ids and "slow_tail" in ids
    assert d["slow_tail"]["factors"][0]["value"] == "typed"
    assert not ev.perf.diagnose([rec(4000)] * 5)["enough"]


def test_diagnosis_becomes_proposals_without_changing_anything(ev):
    rs = [rec(4000) for _ in range(60)] + [rec(20000, speaker="typed") for _ in range(12)] + [rec(4000, ms=False) for _ in range(3)]
    ps = ev.perf.proposals_from(ev.perf.diagnose(rs))
    ids = [ev.proposals.add(p) for p in ps]
    assert ids and all(i for i in ids)
    assert all(p["status"] == "pending" for p in ev.store.proposals("pending"))


def test_conversation_active_fails_safe(ev):
    assert ev.perf.conversation_active() is True                           # no log: assume busy
    import sqlite3
    (ev.root / "data").mkdir()
    db = sqlite3.connect(ev.root / "data" / "memory.sqlite")
    db.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, role TEXT, content TEXT, ts REAL)")
    db.execute("INSERT INTO turns (role, content, ts) VALUES ('user','x',?)", (time.time() - 600,)); db.commit(); db.close()
    assert ev.perf.conversation_active(120) is False and ev.perf.conversation_active(900) is True


# ---------- sandboxed experiments ----------
BASE = "import time\ndef run(c):\n    time.sleep(0.01)\n    return c * 2\n"


def test_experiment_verdicts(ev):
    cases = list(range(16))
    assert ev.experiment.run("fast", BASE, "def run(c):\n    return c * 2\n", cases)["verdict"] == "better"
    assert ev.experiment.run("wrong", BASE, "def run(c):\n    return c * 3\n", cases)["verdict"] == "worse"            # faster is irrelevant if the answers differ
    assert ev.experiment.run("same", BASE, BASE, cases)["verdict"] == "same"
    assert ev.experiment.run("crash", BASE, "def run(c):\n    raise ValueError()\n", cases)["verdict"] == "worse"
    assert ev.experiment.run("broken", BASE, "this is not python", cases)["ok"] is False
    assert [r["name"] for r in ev.store.conn().execute("SELECT name FROM experiments")] and ev.audit.verify()["ok"]


def test_experiment_sandbox_blocks_reads_writes_and_network(ev, tmp_path):
    (ev.root / "data").mkdir(exist_ok=True); (ev.root / "config").mkdir(exist_ok=True)
    (ev.root / "data" / "secret.txt").write_text("s"); (ev.root / "config" / "claude.json").write_text("{}")
    box = ev.paths.DATA / "sandbox" / "probe"; box.mkdir(parents=True)
    (box / "p.py").write_text(f'''
import json, socket
o = {{}}
for k, f in (("read_data", lambda: open({str(ev.root / "data" / "secret.txt")!r}).read()), ("read_config", lambda: open({str(ev.root / "config" / "claude.json")!r}).read()),
             ("write_outside", lambda: open({str(ev.root / "pwned.txt")!r}, "w").write("x")), ("write_box", lambda: open("ok.txt", "w").write("x")),
             ("net", lambda: socket.create_connection(("93.184.216.34", 80), timeout=2)), ("loopback", lambda: socket.create_connection(("127.0.0.1", 9), timeout=1))):
    try:
        f(); o[k] = "ALLOWED"
    except Exception as e:
        o[k] = type(e).__name__
print(json.dumps(o))
''')
    for lh in (False, True):
        p = subprocess.run(["/usr/bin/sandbox-exec", "-p", ev.experiment.profile(box, lh), sys.executable, "-I", str(box / "p.py")], capture_output=True, text=True, cwd=str(box), env={"PATH": "/usr/bin:/bin", "HOME": str(box)})
        o = json.loads(p.stdout)
        assert o["read_data"] == "PermissionError" and o["read_config"] == "PermissionError" and o["write_outside"] == "PermissionError" and o["write_box"] == "ALLOWED"
        assert o["net"] != "ALLOWED"
        assert (o["loopback"] == "PermissionError") is (not lh)           # loopback only when the experiment asks for it (it refuses the connection but isn't blocked)
    assert not (ev.root / "pwned.txt").exists()


# ---------- tunables ----------
def test_tunables_bounds_steps_cooldown_and_revert(ev):
    T = ev.tunables
    assert not T.apply("core.model", "x", "r")["ok"] and not T.apply("pin.hash", 1, "r")["ok"]            # not on the list
    assert not T.apply("dream_sync.every_minutes", 5, "r")["ok"]                                         # below minimum
    assert not T.apply("dream_sync.every_minutes", 100, "r")["ok"]                                       # step too big (30 -> 100)
    t0 = time.time()
    r = T.apply("dream_sync.every_minutes", 45, "test", now=t0)
    assert r["ok"] and json.loads(ev.paths.CONFIG.read_text())["dream_sync"]["every_minutes"] == 45
    assert T.apply("dream_sync.every_minutes", 60, "again", now=t0 + 60)["why"] == "cooling down"
    assert T.apply("dream_sync.every_minutes", 60, "owner does it", by="owner", now=t0 + 60)["ok"]       # a person is not on the autotune cooldown
    assert T.revert(r["change"])["restored"] == 30 and ev.tunables._get("dream_sync.every_minutes") == 30
    assert T.revert(r["change"])["ok"] is False
    assert "tunable.changed" in [e["event"] for e in ev.audit.tail(20)] and ev.audit.verify()["ok"]


def test_autotune_rules(ev):
    T, s = ev.tunables, ev.store
    def syncs(rows):
        with s.conn() as c:
            for tower, q, w in rows:
                c.execute("INSERT INTO syncs (t, tower, queued, oldest_wait_s) VALUES (?,?,?,?)", (time.time(), tower, q, w))
    syncs([("offline", 1, 0)] * 5)
    assert T.autotune() == []                                                         # fewer than 6 samples: do nothing
    syncs([("online", 0, 0)])
    r = T.autotune()
    assert r[0]["ok"] and r[0]["new"] == 45                                           # Tower away on 5 of 6 -> check less often
    assert T.autotune()[0]["why"] == "cooling down"
    with s.conn() as c:
        c.execute("DELETE FROM syncs"); c.execute("DELETE FROM tunable_changes")
    syncs([("online", 2, 4 * 45 * 60)] * 6)                                          # the interval is now 45 min (the first rule raised it)
    assert T.autotune()[0]["new"] == 30                                               # work waited > 2 intervals while online -> check more often


# ---------- snapshots and rollback ----------
def test_snapshot_restore_needs_pin_and_is_undoable(ev):
    (ev.root / "config").mkdir(); (ev.root / "config" / "evolve.json").write_text('{"v": 1}')
    ev.paths.ensure(); ev.pin.set_pin("4821")
    s = ev.snapshots.create("before")
    assert ev.snapshots.verify(s["id"])["ok"] and "pin" not in json.dumps(s).lower()
    import tarfile
    names = tarfile.open(ev.paths.DATA / "snapshots" / s["id"] / "config.tgz").getnames()
    assert not any("protected" in n or "pin.json" in n for n in names)
    (ev.root / "config" / "evolve.json").write_text('{"v": 2}')
    assert ev.snapshots.restore(s["id"], "0000")["ok"] is False and json.loads((ev.root / "config" / "evolve.json").read_text())["v"] == 2
    r = ev.snapshots.restore(s["id"], "4821")
    assert r["ok"] and json.loads((ev.root / "config" / "evolve.json").read_text())["v"] == 1
    assert ev.snapshots.restore(r["undo_snapshot"], "4821")["ok"] and json.loads((ev.root / "config" / "evolve.json").read_text())["v"] == 2      # the rollback was itself rolled back
    (ev.paths.DATA / "snapshots" / s["id"] / "config.tgz").write_bytes(b"tampered")
    assert ev.snapshots.verify(s["id"])["ok"] is False and ev.snapshots.restore(s["id"], "4821")["ok"] is False


# ---------- patches ----------
def _repo(root):
    run = lambda *a: subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)    # noqa: E731
    run("init", "-q"); run("config", "user.email", "t@t"); run("config", "user.name", "t")
    (root / "tests").mkdir(exist_ok=True); (root / "evolve").mkdir(exist_ok=True)
    (root / "feature.py").write_text("def f():\n    return 1\n")
    (root / "tests" / "test_feature.py").write_text("import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))\nimport feature\n\ndef test_f():\n    assert feature.f() == 2\n")
    run("add", "-A"); run("commit", "-qm", "init")
    return run

GOOD = "--- a/feature.py\n+++ b/feature.py\n@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return 2\n"


def test_patch_is_tried_in_an_isolated_copy_and_protected_paths_refused(ev):
    run = _repo(ev.root)
    ev.paths.ensure(); ev.pin.set_pin("4821")
    pid = ev.proposals.add({"title": "p", "solution": "s"})
    r = ev.patches.prepare(pid, GOOD, ["tests/test_feature.py"])
    assert r["ok"] and r["all_pass"] and r["test_results"]["tests/test_feature.py"]["passed"]
    assert (ev.root / "feature.py").read_text().count("return 1") == 1                            # production untouched
    assert not list((ev.paths.DATA / "patches").glob("wt-*")) and subprocess.run(["git", "-C", str(ev.root), "worktree", "list"], capture_output=True, text=True).stdout.count("\n") == 1
    assert ev.patches.prepare(pid, GOOD, ["feature.py"])["ok"] is False                           # only test files may be run
    for evil in ("evolve/pin.py", "evolve/gate.py", "core/permissions.py", "config/claude.json", "../outside.py", "/etc/passwd", "evolve/social/guard.py"):
        d = f"--- a/{evil}\n+++ b/{evil}\n@@ -0,0 +1 @@\n+x\n"
        assert ev.patches.prepare(pid, d, ["tests/test_feature.py"])["ok"] is False, evil
    bad = ev.patches.prepare(pid, GOOD.replace("return 1", "return 9"), ["tests/test_feature.py"])
    assert bad["ok"] is False and "does not apply" in bad["why"]
    # apply: needs approval, a passing prepared patch, and the PIN
    assert ev.patches.apply(pid, "4821")["ok"] is False                                           # not approved yet
    ev.patches.prepare(pid, GOOD, ["tests/test_feature.py"])
    assert ev.proposals.decide(pid, True, "4821")["ok"]
    assert ev.patches.apply(pid, "0000")["ok"] is False
    a = ev.patches.apply(pid, "4821")
    assert a["ok"] and "return 2" in (ev.root / "feature.py").read_text() and a["snapshot"]
    assert ev.store.proposals("applied")[0]["id"] == pid
    subprocess.run(["git", "-C", str(ev.root), "apply", "-R", str(ev.paths.DATA / "patches" / f"{pid}.patch")], check=True)         # the undo works
    assert "return 1" in (ev.root / "feature.py").read_text()


def test_failing_patch_tests_block_apply(ev):
    _repo(ev.root)
    ev.paths.ensure(); ev.pin.set_pin("4821")
    pid = ev.proposals.add({"title": "p2", "solution": "s"})
    noop = "--- a/feature.py\n+++ b/feature.py\n@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return 3\n"
    r = ev.patches.prepare(pid, noop, ["tests/test_feature.py"])
    assert r["ok"] and r["all_pass"] is False
    ev.proposals.decide(pid, True, "4821")
    assert "did not all pass" in ev.patches.apply(pid, "4821")["why"]


# ---------- dependency intake ----------
def wheel(license_line="License: MIT", extra="", native=False):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("tinypkg-1.0.dist-info/METADATA", f"Metadata-Version: 2.1\nName: tinypkg\nVersion: 1.0\n{license_line}\nRequires-Dist: other>=1\n{extra}")
        z.writestr("tinypkg/__init__.py", "X = 1\n")
        z.writestr("tinypkg-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        z.writestr("tinypkg-1.0.dist-info/RECORD", "")
        if native:
            z.writestr("tinypkg/_x.so", "bin")
    return b.getvalue()


URL = "https://files.pythonhosted.org/packages/tinypkg-1.0-py3-none-any.whl"


def test_dependency_intake_checks_before_anything_happens(ev):
    d = ev.deps
    data = wheel()
    sha = hashlib.sha256(data).hexdigest()
    get = lambda u: data      # noqa: E731
    for args, why in (({"name": "tinypkg", "version": "latest", "sha256": sha, "url": URL}, "exact"), ({"name": "tinypkg", "version": "1.0", "sha256": "abc", "url": URL}, "SHA-256"),
                      ({"name": "tinypkg", "version": "1.0", "sha256": sha, "url": "https://evil.example/tinypkg-1.0-py3-none-any.whl"}, "host not approved"),
                      ({"name": "tinypkg", "version": "1.0", "sha256": sha, "url": "http://files.pythonhosted.org/x.whl"}, "host not approved"),
                      ({"name": "tinypkg", "version": "1.0", "sha256": sha, "url": "https://files.pythonhosted.org/x.tar.gz"}, "wheel"),
                      ({"name": "../x", "version": "1.0", "sha256": sha, "url": URL}, "name")):
        r = d.intake(getter=get, trial=False, **args)
        assert r["ok"] is False and why in r["why"], args
    wrong = d.intake("tinypkg", "1.0", "0" * 64, URL, getter=get, trial=False)
    assert wrong["ok"] is False and "does not match" in wrong["why"] and not list((ev.paths.DATA / "quarantine").glob("*.whl"))        # mismatched file deleted
    ok = d.intake("tinypkg", "1.0", sha, URL, getter=get, trial=False)
    assert ok["ok"] and ok["review"]["license_ok"] and ok["review"]["requires"] == ["other>=1"] and "acceptable" in ok["recommendation"]
    gpl = wheel("License: GPL-3.0")
    r = d.intake("tinypkg", "1.0", hashlib.sha256(gpl).hexdigest(), URL, getter=lambda u: gpl, trial=False)
    assert r["review"]["license_ok"] is False and r["recommendation"].startswith("do not add")
    assert wheel(native=True) and d.review(io.BytesIO(wheel(native=True)))["has_native_code"]
    assert ev.store.conn().execute("SELECT COUNT(*) FROM dependencies").fetchone()[0] == 2 and ev.audit.verify()["ok"]


def test_dependency_trial_install_is_isolated_and_never_touches_this_environment(ev):
    data = wheel()
    r = ev.deps.intake("tinypkg", "1.0", hashlib.sha256(data).hexdigest(), URL, getter=lambda u: data, trial=True)
    assert r["trial"]["ok"] is True
    p = subprocess.run([sys.executable, "-c", "import tinypkg"], capture_output=True)
    assert p.returncode != 0                                                  # not installed anywhere Echo runs


# ---------- LoRA gate ----------
def test_lora_gate(ev):
    import sqlite3
    ev.pin.set_pin("4821")
    e = ev.lora.eligibility(ev.root)
    assert e["eligible"] is False and any("kept training examples" in r for r in e["reasons"])
    r = ev.lora.authorize("4821", ev.root)
    assert r["ok"] is False and "not eligible" in r["why"] and not ev.lora.AUTH().exists()          # no evidence -> no authorisation, even with the right PIN
    (ev.root / "data" / "daydream").mkdir(parents=True)
    db = sqlite3.connect(ev.root / "data" / "daydream" / "examples.sqlite")
    db.execute("CREATE TABLE examples (id INTEGER PRIMARY KEY, at REAL, include INTEGER)")
    now = time.time()
    db.executemany("INSERT INTO examples (at, include) VALUES (?,1)", [(now - 20 * 86400 + i * 8 * 3600, ) for i in range(60)]); db.commit(); db.close()
    e = ev.lora.eligibility(ev.root)
    assert e["kept_examples"] == 60 and e["span_days"] >= 14 and any("not worse than the frozen baseline" in r or "no conversation baseline" in r for r in e["reasons"])


def test_wait_breakdown_separates_model_work_from_everything_else(ev):
    def r(first, prompt_ms, load=0, **k):
        d = rec(first, **k); d["prompt_ms"], d["load_ms"] = prompt_ms, load
        return d
    mostly_other = [r(4000, 1500) for _ in range(40)] + [r(25000, 1500) for _ in range(10)]             # slow replies where the model itself was quick
    d = ev.perf.diagnose(mostly_other)
    assert d["wait_breakdown"]["turns_with_timing"] == 50 and "slow_tail_is_not_the_model" in [f["id"] for f in d["findings"]]
    mostly_model = [r(4000, 3500) for _ in range(40)] + [r(25000, 22000) for _ in range(10)]
    ids = [f["id"] for f in ev.perf.diagnose(mostly_model)["findings"]]
    assert "slow_tail_is_the_model" in ids and "slow_tail_is_not_the_model" not in ids
    assert "wait_breakdown" in ev.perf.diagnose([rec(4000)] * 40) and ev.perf.diagnose([rec(4000)] * 40)["wait_breakdown"]["turns_with_timing"] == 0     # old records without timing are fine
