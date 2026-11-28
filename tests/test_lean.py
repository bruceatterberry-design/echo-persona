"""Lean 4 assist: core/lean.py (exact arithmetic, logic checks, guarded runner) and core/leanassist.py (trigger, formalize, note)."""
import json
import sqlite3
import subprocess

import pytest
from fastapi.testclient import TestClient

from core import lean, leanassist
from core.config import PersonaConfig
from core.llm import EchoBackend
from core.server import create_app
from memory.store import MemoryStore

needs_lean = pytest.mark.skipif(not lean.available(), reason="Lean 4 is not installed")


# ---------------------------------------------------------------- arithmetic
@needs_lean
@pytest.mark.parametrize("expr,value", [("17*23", "391"), ("450*10/6", "750"), ("40 - 4*6.75", "13"), ("0.15*240", "36"),
                                        ("2^100", "1267650600228229401496703205376"), ("17 % 5", "2"), ("7/3", "7/3"),
                                        ("1/3+1/6", "1/2"), ("-7/2", "-7/2"), ("(1+2)*(3+4)", "21"), ("1,000 * 3", "3000"),
                                        ("12 × 12 ÷ 4", "36")])
def test_calculate_is_exact(expr, value):
    r = lean.calculate(expr)
    assert r["ok"] and r["value"] == value, r


@needs_lean
def test_decimal_view():
    assert lean.calculate("7/3")["decimal"].startswith("2.3333333333")
    assert lean.calculate("1/8")["decimal"] == "0.125"


@pytest.mark.parametrize("bad", ["import os", "17 apples", "12 +", "(1+2", "1/0", "2^1000000", "2^0.5", "3 % 0", "", "()", "1 % 2 + 3",
                                 "#eval IO.println 1", "17 * x"])
def test_calculate_refuses_anything_else(bad):
    r = lean.calculate(bad)
    assert r["ok"] is False and r["why"]


# ---------------------------------------------------------------- logic
@needs_lean
def test_logic_verdicts():
    assert lean.check_logic(["rain -> cancelled", "!cancelled"], "!rain")["verdict"] == "follows"
    assert lean.check_logic(["a -> b"], "b -> a")["verdict"] == "undetermined"
    assert lean.check_logic(["a -> b", "!b"], "a")["verdict"] == "contradicts"
    r = lean.check_logic(["closed_sundays", "bought_bread_sunday", "bought_bread_sunday -> !closed_sundays"], "bought_bread_sunday")
    assert r["verdict"] == "inconsistent_premises"
    assert lean.check_logic(["ann_taller_ben", "ben_taller_cara", "ann_taller_ben & ben_taller_cara -> ann_taller_cara"], "ann_taller_cara")["verdict"] == "follows"


@needs_lean
def test_logic_operators_and_precedence():
    assert lean.check_logic(["a | b", "!a"], "b")["verdict"] == "follows"
    assert lean.check_logic(["a <-> b", "a"], "b")["verdict"] == "follows"
    assert lean.check_logic(["a xor b", "a"], "!b")["verdict"] == "follows"
    assert lean.check_logic(["a -> b -> c", "a", "b"], "c")["verdict"] == "follows"        # implies is right-associative
    assert lean.check_logic(["not a and b"], "b")["verdict"] == "follows"                  # not binds tightest
    assert lean.check_logic(["a", "A -> B"], "b")["verdict"] == "follows"                   # names are case-insensitive
    assert lean.check_logic(["a ∧ b"], "a")["verdict"] == "follows"


@needs_lean
def test_undetermined_comes_with_an_example():
    r = lean.check_logic(["a -> b"], "b -> a")
    assert r["verdict"] == "undetermined" and r["counter"]


@pytest.mark.parametrize("prem,concl", [([], "a"), (["a"] * 13, "a"), (["a &"], "a"), (["a"], ""), (["a $ b"], "a"), ("a", "a"),
                                        ([f"p{i}" for i in range(11)], "p0")])
def test_logic_refuses_bad_input(prem, concl):
    r = lean.check_logic(prem, concl)
    assert r["ok"] is False and r["why"]


# ---------------------------------------------------------------- the guarded runner
@pytest.mark.parametrize("code", ['import Lean', '#eval IO.println "x"', 'open IO', 'unsafe def f := 1', '@[extern "c"] def f := 1',
                                  'macro "x" : term => `(1)', 'run_cmd pure ()', '#eval System.Platform.numBits', 'def main : IO Unit := pure ()',
                                  'example : 1 = 1 := by native_decide', 'theorem t : 1 = 2 := sorry', 'initialize x : Nat ← pure 1'])
def test_guard_refuses(code):
    assert lean.guard(code) is not None
    assert lean.run_lean(code)["why"].startswith("refused")


def test_guard_allows_ordinary_code_and_limits_size():
    assert lean.guard("def f (n : Nat) : Nat := n * 2\n#eval f 21\nexample : f 3 = 6 := by decide") is None
    assert "too long" in lean.guard("x" * (lean.CODE_MAX + 1))
    assert lean.guard("   ") == "no code"


@needs_lean
def test_run_lean_and_errors_and_timeout():
    ok = lean.run_lean("def f (n : Nat) : Nat := n * 2\n#eval f 21\nexample : f 3 = 6 := by decide")
    assert ok["ok"] and ok["out"].strip() == "42"
    bad = lean.run_lean("example : 2 + 2 = 5 := by decide")
    assert not bad["ok"] and "false" in bad["out"].lower()
    loop = lean.run_lean("partial def f (n : Nat) : Nat := f (n + 1)\n#eval f 0", timeout=2)
    assert not loop["ok"] and "timed out" in loop["why"] and loop["ms"] < 6000


@pytest.mark.skipif(not __import__("pathlib").Path("/usr/bin/sandbox-exec").exists(), reason="no sandbox-exec")
def test_the_sandbox_profile_blocks_writes_outside_its_folder_and_network(tmp_path):
    prof = lean._profile(str(tmp_path.resolve()))
    inside = subprocess.run(["/usr/bin/sandbox-exec", "-p", prof, "/usr/bin/touch", str(tmp_path / "ok")], capture_output=True)
    outside = subprocess.run(["/usr/bin/sandbox-exec", "-p", prof, "/usr/bin/touch", "/private/tmp/echo-lean-should-not-exist"], capture_output=True)
    assert inside.returncode == 0 and (tmp_path / "ok").exists()
    assert outside.returncode != 0 and not __import__("pathlib").Path("/private/tmp/echo-lean-should-not-exist").exists()
    net = subprocess.run(["/usr/bin/sandbox-exec", "-p", prof, "/usr/bin/nc", "-z", "-w", "2", "1.1.1.1", "53"], capture_output=True)
    assert net.returncode != 0


# ---------------------------------------------------------------- the trigger rule
@pytest.mark.parametrize("text,kind", [
    ("What is 17 times 23?", "arithmetic"), ("I buy 4 boards at $6.75 each and pay with $40. What is my change?", "arithmetic"),
    ("What is 15 percent of 240?", "arithmetic"), ("how many are left if I take away 7?", "arithmetic"),
    ("Is there a contradiction? 'The shop is closed Sundays. I bought bread there on Sunday.'", "logic"),
    ("Ann is taller than Ben. Ben is taller than Cara. Who is the shortest?", "logic"),
    ("If it rains the picnic is cancelled. It was not cancelled. Does that mean it did not rain?", "logic"),
    ("Good morning!", None), ("The tomatoes are tall now.", None), ("I got the job!", None), ("Tell me about the cats.", None),
    ("I was 23 when we married", None)])
def test_wants(text, kind):
    assert leanassist.wants(text) == kind


def test_wants_ignores_long_messages():
    assert leanassist.wants("What is 17 times 23? " + "blah " * 200) is None


# ---------------------------------------------------------------- formalize and note
@needs_lean
def test_check_and_note_arithmetic():
    res = leanassist.check({"kind": "arithmetic", "expression": "17*23", "premises": [], "conclusion": ""})
    n = leanassist.note(res)
    assert "17*23 = 391" in n and "Lean 4" in n and n.startswith("[") and n.endswith("]")
    assert "about 2.33" in leanassist.note(leanassist.check({"kind": "arithmetic", "expression": "7/3"}))


@needs_lean
def test_check_and_note_logic():
    res = leanassist.check({"kind": "logic", "expression": "", "premises": ["shop_opens -> sam_early", "!sam_early"], "conclusion": "shop_opens"})
    n = leanassist.note(res)
    assert "OPPOSITE" in n and "shop_opens" in n and "common sense" in n
    res = leanassist.check({"kind": "logic", "premises": ["a", "b -> !a", "b"], "conclusion": "false"})
    assert "contradict each other" in leanassist.note(res)


def test_nothing_usable_means_no_note():
    assert leanassist.note(None) == "" and leanassist.note({"ok": False, "kind": "arithmetic"}) == ""
    assert leanassist.check(None) is None and leanassist.check({"kind": "none"}) is None
    assert leanassist.check({"kind": "logic", "premises": [], "conclusion": "a"}) is None
    assert leanassist.note(leanassist.check({"kind": "arithmetic", "expression": "1/0"})) == ""


def test_formalize_survives_failures(monkeypatch):
    import httpx

    def boom(*a, **k):
        raise httpx.ConnectError("no")
    monkeypatch.setattr(httpx, "post", boom)
    assert leanassist.formalize("http://127.0.0.1:1", "m", "What is 2 plus 2?") is None

    class R:
        def raise_for_status(self): pass
        def json(self): return {"message": {"content": "not json"}}
    monkeypatch.setattr(httpx, "post", lambda *a, **k: R())
    assert leanassist.formalize("http://x", "m", "What is 2 plus 2?") is None

    class R2(R):
        def json(self): return {"message": {"content": json.dumps({"kind": "arithmetic", "expression": "2+2", "premises": [], "conclusion": ""})}}
    monkeypatch.setattr(httpx, "post", lambda *a, **k: R2())
    assert leanassist.formalize("http://x", "m", "What is 2 plus 2?")["expression"] == "2+2"


# ---------------------------------------------------------------- through the real reply path
def ask(client, text):
    out = []
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"text": text})
        while not ((m := ws.receive_json())["type"] == "state" and m["state"] == "idle"):
            if m["type"] == "reply":
                out.append(m.get("text", ""))
    return " ".join(out)


def hints(tmp_path):
    rows = sqlite3.connect(tmp_path / "workspace.sqlite").execute("SELECT record FROM turns ORDER BY id").fetchall()
    return [json.loads(r[0])["hints"] for r in rows]


@needs_lean
def test_reply_path_adds_the_note_only_when_on(tmp_path, monkeypatch):
    monkeypatch.setattr(leanassist, "formalize", lambda *a, **k: {"kind": "arithmetic", "expression": "17*23", "premises": [], "conclusion": ""})
    monkeypatch.setenv("ECHO_LEAN", "1")
    c = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    ask(c, "What is 17 times 23?")
    ask(c, "Good morning!")
    h = hints(tmp_path)
    assert "lean_check" in h[0] and "lean_check" not in h[1]
    assert c.get("/api/lean").json()["switch"] is True


def test_reply_path_off_by_default(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(leanassist, "formalize", lambda *a, **k: called.append(1))
    monkeypatch.setenv("ECHO_LEAN", "0")   # off, whatever the live config says
    c = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    ask(c, "What is 17 times 23?")
    assert not called and "lean_check" not in hints(tmp_path)[0]


@needs_lean
def test_a_failing_formalizer_never_breaks_a_turn(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(leanassist, "formalize", boom)
    monkeypatch.setenv("ECHO_LEAN", "1")
    c = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    assert ask(c, "What is 17 times 23?")
    assert "lean_check" not in hints(tmp_path)[0]


def test_without_a_sandbox_it_refuses_instead_of_running(monkeypatch):
    monkeypatch.setattr(lean, "_sandbox_argv", lambda *a: None)
    r = lean.run_lean("#eval 1 + 1")
    assert not r["ok"] and "no sandbox" in r["why"]
    assert lean.calculate("1+1")["ok"] is False


@needs_lean
def test_a_registered_sandbox_is_used(monkeypatch):
    seen = []

    def hook(lean_bin, f, tmp):
        seen.append(tmp)
        return [lean_bin, f]
    monkeypatch.setattr(lean, "_sandbox_hook", hook)
    assert lean.run_lean("#eval 6 * 7")["out"].strip() == "42" and seen


# ---------------------------------------------------------------- fixes from the tower's review (2026-11-11)
def test_guard_blocks_quoted_names():
    for code in ['#eval «IO».println 1', 'def «x» := 1', 'example := «open»']:
        assert lean.guard(code) is not None


@needs_lean
def test_logic_check_with_unicode_source_and_clean_output():
    assert lean.check_logic(["a -> b", "a"], "b")["verdict"] == "follows"       # the source contains ∀ and ∃
    bad = lean.run_lean("example : 1 = 2 := by decide")
    assert "echo-lean-" not in bad["out"] and "/private" not in bad["out"] and "/var/" not in bad["out"]


@needs_lean
def test_counterexample_shows_both_cases():
    r = lean.check_logic(["a -> b"], "b -> a")
    assert set(r["counter"]) == {"conclusion_true", "conclusion_false"}


def test_find_lean_prefers_newest_real_toolchain_and_never_the_proxy(tmp_path, monkeypatch):
    home = tmp_path / ".elan"
    for v in ("v4.9.0", "v4.35.0", "v4.10.0"):
        b = home / "toolchains" / f"leanprover--lean4---{v}" / "bin"
        b.mkdir(parents=True)
        (b / "lean").write_text("#!/bin/sh\n")
    (home / "bin").mkdir()
    (home / "bin" / "lean").write_text("#!/bin/sh\n")                              # elan's proxy: must never be chosen
    monkeypatch.setenv("ELAN_HOME", str(home))
    monkeypatch.delenv("ECHO_LEAN_BIN", raising=False)
    monkeypatch.setattr(lean, "_bin", None)
    monkeypatch.setenv("PATH", str(home / "bin"))
    assert "v4.35.0" in lean.find_lean() and "toolchains" in lean.find_lean()
    monkeypatch.setattr(lean, "_bin", None)
    monkeypatch.setenv("ECHO_LEAN_BIN", str(home / "bin" / "lean"))               # even if pointed at the proxy
    assert "toolchains" in lean.find_lean()


@needs_lean
@pytest.mark.skipif(__import__("os").name != "posix", reason="uses pgrep; the tower writes its own Windows version")
def test_a_timeout_leaves_nothing_running():
    import os
    import time
    pids_before = subprocess.run(["pgrep", "-f", "check.lean"], capture_output=True, text=True).stdout.split()
    r = lean.run_lean("partial def f (n : Nat) : Nat := f (n + 1)\n#eval f 0", timeout=2)
    assert "timed out" in r["why"]
    time.sleep(0.5)
    pids_after = subprocess.run(["pgrep", "-f", "check.lean"], capture_output=True, text=True).stdout.split()
    assert len(pids_after) <= len(pids_before) and os.name == "posix"


def test_scrub_removes_the_folder_in_every_spelling():
    raw, res = r"C:\Users\OWNERA~1\AppData\Local\Temp\echo-lean-x1", r"C:\Users\the owner Name\AppData\Local\Temp\echo-lean-x1"
    out = f"{res}\\check.lean:1:2: error\n{res.replace(chr(92), '/')}/check.lean:3\n{raw}\\check.lean:4\n{raw.replace(chr(92), '/')}/check.lean:5"
    clean = lean.scrub(out, res, raw)
    assert "Users" not in clean and "echo-lean" not in clean and "OWNERA" not in clean and clean.count("check.lean") == 4
    assert lean.scrub("plain text", "") == "plain text"


# ---------------------------------------------------------------- the coding path (write, check, fix)
@pytest.mark.parametrize("text,kind", [
    ("Can you prove that n + 0 = n in Lean?", "code"), ("Write a Lean 4 function that doubles a number", "code"),
    ("Prove that 2 + 2 = 4", "code"), ("Is this theorem true: a and b equals b and a?", "code"),
    ("Write me a Python script to rename files", None), ("Can you write some code for my website?", None)])
def test_wants_code(text, kind):
    assert leanassist.wants(text) == kind


def scripted(*codes):
    it = iter(codes)
    return lambda host, model, text, previous="", errors="": next(it, None)


def test_code_loop_first_try():
    r = leanassist.code_loop("h", "m", "q", writer=scripted("good"), runner=lambda c: {"ok": True, "out": "42\n", "why": ""})
    assert r["ok"] and r["rounds"] == 1 and r["code"] == "good" and r["out"] == "42"


def test_code_loop_fixes_on_round_two_and_gets_the_errors():
    seen = []

    def writer(host, model, text, previous="", errors=""):
        seen.append((previous, errors))
        return "bad" if not previous else "fixed"
    runner = lambda c: {"ok": c == "fixed", "out": "line 1: error: oops", "why": "" if c == "fixed" else "Lean reported errors"}  # noqa: E731
    r = leanassist.code_loop("h", "m", "q", writer=writer, runner=runner)
    assert r["ok"] and r["rounds"] == 2 and seen[1][0] == "bad" and "oops" in seen[1][1]


def test_code_loop_gives_up_after_the_rounds_and_says_so():
    r = leanassist.code_loop("h", "m", "q", writer=scripted("a", "b", "c", "d"), runner=lambda c: {"ok": False, "out": "err", "why": "Lean reported errors"})
    assert not r["ok"] and r["rounds"] == leanassist.CODE_ROUNDS == 2
    n = leanassist.note(r)
    assert "could not get it to check" in n and "do not claim that it works" in n


def test_code_loop_stops_early_on_a_refusal_or_no_code():
    calls = []
    r = leanassist.code_loop("h", "m", "q", writer=scripted("a", "b", "c"), runner=lambda c: calls.append(c) or {"ok": False, "out": "", "why": "refused: not allowed in checked code: 'IO'"})
    assert not r["ok"] and len(calls) == 1
    r = leanassist.code_loop("h", "m", "q", writer=scripted(), runner=lambda c: {"ok": True, "out": "", "why": ""})
    assert not r["ok"] and r["why"] == "the model gave no code"


def test_code_note_claims_only_what_lean_accepted():
    n = leanassist.note({"kind": "code", "ok": True, "code": "example : 2 + 2 = 4 := by decide", "out": "", "rounds": 2, "why": ""})
    assert "Lean accepted it" in n and f"round 2 of {leanassist.CODE_ROUNDS}" in n and "by decide" in n and "I claim nothing beyond" in n


@needs_lean
def test_code_loop_with_real_lean():
    good = "def double (n : Nat) : Nat := n * 2\n#eval double 21\nexample : double 4 = 8 := by decide"
    r = leanassist.code_loop("h", "m", "q", writer=scripted(good))
    assert r["ok"] and r["out"] == "42"
    r = leanassist.code_loop("h", "m", "q", writer=scripted("example : 2 + 2 = 5 := by decide", "import Lean", "example : 1 = 1 := rfl"))
    assert not r["ok"] and r["rounds"] <= 2                  # a false claim never passes; an import is refused and stops the loop


@needs_lean
def test_reply_path_for_code_says_so_at_once_and_adds_the_note(tmp_path, monkeypatch):
    monkeypatch.setattr(leanassist, "code_loop", lambda *a, **k: {"kind": "code", "ok": True, "code": "example : 2 + 2 = 4 := by decide", "out": "", "rounds": 1, "why": ""})
    monkeypatch.setenv("ECHO_LEAN", "1")
    c = TestClient(create_app(PersonaConfig(), EchoBackend(), MemoryStore(tmp_path / "m.sqlite")))
    deltas = []
    with c.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"text": "Can you prove that 2 + 2 = 4 in Lean?"})
        while not ((m := ws.receive_json())["type"] == "state" and m["state"] == "idle"):
            if m["type"] == "delta":
                deltas.append(m["text"])
            if m["type"] == "reply":
                reply = m["text"]
    assert deltas and deltas[0].startswith("Let me write that and check it in Lean.") and reply.startswith("Let me write that")
    assert "lean_check" in hints(tmp_path)[0]
