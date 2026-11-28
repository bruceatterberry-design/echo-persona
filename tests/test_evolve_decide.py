"""the owner's decisions from the screens: research accept/reject, proposal approve/reject, lesson apply: all PIN-gated, handled by the core before plugin code."""
import json
import shutil
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def ev(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, decide, lessons, paths, pin, proposals, store
    paths.ensure(); pin.set_pin("4821")
    added, lessons_added = [], []
    madd = lambda text, conf, src: added.append((text, conf, src)) or 77        # noqa: E731
    ladd = lambda text, src: lessons_added.append((text, src)) or 31            # noqa: E731
    with store.conn() as c:
        c.execute("INSERT INTO candidates (created, text, trust, provenance) VALUES (?,?,?,?)", (time.time(), "Cold air froze the lake early.", "speculative", json.dumps({"providers": ["claude", "tower"], "confidence": 0.9})))
        c.execute("INSERT INTO candidates (created, text, trust, provenance) VALUES (?,?,?,?)", (time.time(), "Another idea.", "speculative", "{}"))
    return type("E", (), dict(audit=audit, decide=decide, lessons=lessons, paths=paths, pin=pin, proposals=proposals, store=store, madd=madd, ladd=ladd, added=added, ladded=lessons_added, root=tmp_path))


def run(ev, kind, i, action, pin_code="4821"):
    return ev.decide.run(kind, i, action, pin_code, memory_adder=ev.madd, lesson_adder=ev.ladd)


def test_research_decisions(ev):
    w = ev.decide.waiting()
    assert [c["id"] for c in w["candidates"]] == [2, 1] and w["candidates"][1]["providers"] == ["claude", "tower"]
    assert run(ev, "candidate", 1, "accept", "0000")["ok"] is False and ev.added == []               # wrong PIN: nothing saved
    r = run(ev, "candidate", 1, "accept")
    assert r["ok"] and r["memory_id"] == 77 and "not a fact" in r["note"]
    text, conf, src = ev.added[0]
    assert text.startswith("(Unverified research, not told by the owner)") and conf == 0.6 and src.startswith("evolve:unverified:claude,tower")
    assert run(ev, "candidate", 1, "accept")["ok"] is False                                           # only once
    assert run(ev, "candidate", 2, "reject") == {"ok": True, "status": "rejected"} and len(ev.added) == 1
    assert ev.decide.waiting()["candidates"] == []


def test_proposal_decisions_and_protected_class(ev):
    a = ev.proposals.add({"title": "A", "solution": "s", "problem": "p"})
    b = ev.proposals.add({"title": "B", "solution": "s", "risk_class": "protected"})
    assert {p["id"] for p in ev.decide.waiting()["proposals"]} == {a, b}
    assert run(ev, "proposal", a, "approve", "1111")["ok"] is False
    assert run(ev, "proposal", a, "approve")["ok"]
    assert a not in {p["id"] for p in ev.decide.waiting()["proposals"]}                              # approved non-lesson proposals leave the list: approving changed nothing else
    assert run(ev, "proposal", b, "approve")["ok"] is False and "protected" in run(ev, "proposal", b, "approve")["why"]
    assert run(ev, "proposal", b, "reject")["ok"]


def test_lesson_needs_approval_then_apply(ev):
    from evolve import lessons
    m = {"enough": True, "replies": 200, "opener_reuse": 0.3, "near_duplicates": 0.0, "acknowledgment_openers": 0.0, "long_reply_to_short_message": 0.0}
    pid = ev.proposals.add(ev.lessons.suggest(m)[0])
    assert run(ev, "lesson", pid, "apply")["ok"] is False and ev.ladded == []                          # not approved yet
    assert run(ev, "proposal", pid, "approve")["ok"]
    assert any(p["id"] == pid and p["status"] == "approved" for p in ev.decide.waiting()["proposals"])   # approved lesson stays visible for step two
    r = run(ev, "lesson", pid, "apply")
    assert r["ok"] and r["lesson_id"] == 31 and ev.ladded[0][1] == f"evolve-proposal-{pid}"


def test_bad_input_lockout_and_no_pin_in_logs(ev):
    for args in (("candidate", 1, "approve"), ("proposal", 1, "accept"), ("nope", 1, "x"), ("lesson", 1, "reject"), ("candidate", "abc", "accept")):
        assert run(ev, *args)["ok"] is False
    for bad in ("", "12", "abcd", None):
        assert ev.decide.run("candidate", 1, "accept", bad, memory_adder=ev.madd)["ok"] is False
    assert ev.pin._load().get("fails", 0) == 0                                                          # garbage doesn't burn tries
    for _ in range(5):
        run(ev, "candidate", 1, "accept", "9999")
    r = run(ev, "candidate", 1, "accept")                                                               # right PIN refused while locked
    assert r["ok"] is False and "locked" in r["why"].lower() and ev.added == []
    import json as _json
    log = "\n".join(_json.dumps({k: v for k, v in _json.loads(l).items() if k not in ("h", "prev")}) for l in ev.paths.AUDIT.read_text().splitlines())    # the chain's own random hashes can contain any 4 digits by chance
    assert "4821" not in log and "9999" not in log and ev.audit.verify()["ok"]


def test_through_the_core_hook_the_pin_never_reaches_plugin_code(ev, tmp_path, monkeypatch):
    from core import plugins as P
    plug = Path.home() / "newtricks" / "plugins" / "echo-evolve"
    if not plug.is_dir():
        pytest.skip("plugin not present")
    monkeypatch.setattr(P, "DIR", tmp_path / "plug")
    dest = P.DIR / "installed" / "echo-evolve"
    shutil.copytree(plug, dest, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(P, "_loaded", lambda: {"echo-evolve": {"enabled": True}})
    seen = []
    monkeypatch.setattr(P, "run_plugin", lambda *a, **k: seen.append(a) or json.dumps({"plugin": "ran"}))
    P.set_evolve_decide(lambda kind, i, action, pin_code: ev.decide.run(kind, i, action, pin_code, memory_adder=ev.madd))
    try:
        out = json.loads(P.call_tool("echo-evolve", "decide", {"kind": "candidate", "id": 1, "action": "accept", "pin": "4821"}))
        assert out["ok"] and seen == [] and ev.added                                                     # done by the core; the plugin's process never ran
        m = json.loads((dest / "plugin.json").read_text()); m["permissions"] = [p for p in m["permissions"] if p != "evolve:control"]
        (dest / "plugin.json").write_text(json.dumps(m))
        P.call_tool("echo-evolve", "decide", {"kind": "candidate", "id": 2, "action": "accept", "pin": "4821"})
        assert seen and len(ev.added) == 1                                                               # without the permission it is just a plugin tool: nothing decided
    finally:
        P.set_evolve_decide(None)
    assert next(t for t in json.loads((plug / "plugin.json").read_text())["tools"] if t["name"] == "decide")["hidden"] is True


def test_dream_insight_decisions_need_the_pin_and_go_through_the_insight_rules(ev):
    """Phase 6: approving a dream insight from the Evolve screen is PIN-gated and only reaches memory/insights.py through the core's decider."""
    calls = []
    dec = lambda iid, action: calls.append((iid, action)) or {"ok": True, "why": "approved"}          # noqa: E731
    assert ev.decide.run("insight", 3, "approve", "0000", insight_decider=dec)["ok"] is False and calls == []   # wrong PIN: nothing decided
    assert ev.decide.run("insight", 3, "approve", "4821")["ok"] is False                                # no decider wired: refused
    assert ev.decide.run("insight", 3, "bless", "4821", insight_decider=dec)["ok"] is False             # not an allowed action
    assert ev.decide.run("insight", 3, "approve", "4821", insight_decider=dec)["ok"] is True and calls == [(3, "approve")]
    assert ev.decide.run("insight", 3, "reject", "4821", insight_decider=dec)["ok"] is True and calls[-1] == (3, "reject")


def test_decide_py_is_protected_security_code():
    """Every PIN-gated decision (including dream insights) goes through evolve/decide.py, so changing it must be noticed by the supervisor."""
    from evolve import protected
    assert "decide.py" in protected.SECURITY_CODE
    assert protected.current()["code"]["decide.py"]                       # and it is really hashed (the file exists and was read)
