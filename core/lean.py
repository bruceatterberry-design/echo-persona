"""Lean 4 as Echo's exact checker: arithmetic, logic and small programs, verified by a real proof assistant, not guessed.

Three layers, so nothing the model writes reaches Lean unguarded:
  calculate(expr)            the model writes ONLY an arithmetic expression; it is parsed here by a strict grammar and turned into a
                             Lean `#eval` over exact rationals. Lean does the arithmetic (no rounding, no overflow).
  check_logic(premises, c)   the model writes premises and a conclusion in a tiny formula language (and/or/not/->/<->, up to 10
                             atoms); here it is compiled to a Lean `decide` over Bool. Lean answers: follows / contradicts /
                             undetermined / the premises contradict each other. Lean checks the logic of what was written; whether
                             the formula says what the sentence says is still the model's job (the tool result says so).
  run_lean(source)           free-form Lean for "write it and check it": a deny-list (no IO, processes, imports, macros, unsafe),
                             a macOS sandbox (no network, writes only inside a temp folder), a time limit and an output cap.

Nothing here touches the network or Echo's data. Lean 4 core only (no Mathlib): `decide`, `omega`, `simp`, `#eval`.
"""
from __future__ import annotations

import itertools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

TIMEOUT_S = 10
OUT_MAX = 4000
CODE_MAX = 4000
MAX_ATOMS = 10
MAX_EXP = 400
MAX_DIGITS = 4000

_bin: str | None = None


def _version_key(p: Path) -> tuple:
    m = re.search(r"v?(\d+)\.(\d+)\.(\d+)(?:-rc(\d+))?", str(p.parent.parent.name))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 1 if not m or not m.group(4) else 0, int(m.group(4) or 0)) if m else (0, 0, 0, 0, 0)


def _is_real_toolchain(p: str) -> bool:
    """A binary inside an elan 'toolchains' folder, never elan's own stand-in (which would try to download a toolchain)."""
    q = Path(p)
    return q.exists() and q.name in ("lean", "lean.exe") and "toolchains" in q.resolve().parts


def find_lean() -> str | None:
    """The real Lean binary: ECHO_LEAN_BIN, else the NEWEST toolchain under elan's home, else a `lean` on PATH that is one."""
    global _bin
    if _bin and Path(_bin).exists():
        return _bin
    home = Path(os.environ.get("ELAN_HOME") or Path.home() / ".elan")
    found = sorted([*(home / "toolchains").glob("*/bin/lean"), *(home / "toolchains").glob("*/bin/lean.exe")], key=_version_key, reverse=True)
    for c in [os.environ.get("ECHO_LEAN_BIN", ""), *map(str, found), shutil.which("lean") or ""]:
        if c and _is_real_toolchain(c):
            _bin = str(c)
            return _bin
    return None


def available() -> bool:
    return find_lean() is not None and (_sandbox_hook is not None or (sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists()))


# The sandbox is a hook, because every operating system does it differently. On macOS it is sandbox-exec (below). On any other
# system run_lean REFUSES to run until the host registers one with register_sandbox(fn): fn(lean_binary, file, tmp_dir) returns
# the full argv that runs Lean on `file` with NO network access and writes only inside tmp_dir (or None if it cannot).
_sandbox_hook = None


def register_sandbox(fn) -> None:
    global _sandbox_hook
    _sandbox_hook = fn


def _sandbox_argv(lean: str, f: str, tmp: str) -> list[str] | None:
    if _sandbox_hook is not None:
        return _sandbox_hook(lean, f, tmp)
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists():
        return ["/usr/bin/sandbox-exec", "-p", _profile(tmp), lean, f]
    return None




# ---------------------------------------------------------------------------------------------- guarded runner
_DENY = re.compile(
    r"\bimport\b|\bIO\b|\bSystem\b|\bunsafe\b|\bextern\b|\bimplemented_by\b|\bmacro\b|\bsyntax\b|\belab\b|\brun_cmd\b|\brun_meta\b|"
    r"\brun_elab\b|\binitialize\b|\bbuiltin_|\bopen\s+(?:IO|System|Lean)\b|\bLean\.|\bEIO\b|\bBaseIO\b|\bProcess\b|\bFS\b|\bFilePath\b|"
    r"\bGetEnv\b|\bset_option\s+(?:maxRecDepth|maxHeartbeats)\b|\bmain\b|\bnative_decide\b|\bstdin\b|\bstdout\b|\bpanic\b|"
    r"«|»|\bdbg_|\bsorry\b|\bsorryAx\b|\bnotation\b|\binfix|\bprefix\b|\bpostfix\b|\bdeclare_syntax_cat\b|\battribute\b|@\[", re.I)


def guard(source: str) -> str | None:
    """None if the code may be run, else why not."""
    if not source or not source.strip():
        return "no code"
    if len(source) > CODE_MAX:
        return f"too long ({len(source)} characters; the limit is {CODE_MAX})"
    if (m := _DENY.search(source)):
        return f"not allowed in checked code: '{m.group(0)}'"
    return None


def _profile(tmp: str) -> str:
    # read anything (Lean needs its own files), write only in the temp folder, no network at all
    return (f'(version 1)(allow default)(deny network*)(deny file-write* (require-not (subpath "{tmp}")))'
            f'(allow file-write* (literal "/dev/null"))')


def run_lean(source: str, timeout: float = TIMEOUT_S) -> dict:
    """{'ok': bool, 'out': str, 'ms': int, 'why': str}. ok = Lean accepted every line and said nothing worse than an info message."""
    t0 = time.perf_counter()
    if (why := guard(source)):
        return {"ok": False, "out": "", "ms": 0, "why": "refused: " + why}
    lean = find_lean()
    if not lean:
        return {"ok": False, "out": "", "ms": 0, "why": "Lean 4 is not available on this computer"}
    with tempfile.TemporaryDirectory(prefix="echo-lean-", ignore_cleanup_errors=True) as raw:
        tmp = str(Path(raw).resolve())
        f = Path(tmp) / "check.lean"
        f.write_text(source, encoding="utf-8")
        env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "TMPDIR": tmp, "LANG": "C"}
        if sys.platform == "win32":   # Windows needs its system folder to start a process at all
            env = {"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"), "TEMP": tmp, "TMP": tmp, "USERPROFILE": tmp}
        argv = _sandbox_argv(lean, str(f), tmp)
        if not argv:
            return {"ok": False, "out": "", "ms": 0, "why": "no sandbox on this system: register one with lean.register_sandbox()"}
        try:
            code, stdout, stderr = _run(argv, tmp, env, timeout)
        except subprocess.TimeoutExpired:
            return {"ok": False, "out": "", "ms": round((time.perf_counter() - t0) * 1000), "why": f"timed out after {timeout:g} s"}
        except OSError as e:
            return {"ok": False, "out": "", "ms": 0, "why": f"could not run Lean ({type(e).__name__})"}
    out = scrub(stdout + stderr, tmp, raw)   # no temp path (or user folder) in the output
    return {"ok": code == 0, "out": out[:OUT_MAX], "ms": round((time.perf_counter() - t0) * 1000),
            "why": "" if code == 0 else "Lean reported errors"}


def scrub(text: str, *paths: str) -> str:
    """Remove the temp folder from Lean's output however it is written: resolved or not, / or \\ (Windows may also print it
    in the short 8.3 form of the user folder: the caller passes the unresolved path too, which is what %TEMP% gives)."""
    forms = set()
    for p in paths:
        if p:
            forms |= {p, p.replace("\\", "/"), p.replace("/", "\\")}
    for p in sorted(forms, key=len, reverse=True):
        text = text.replace(p + "/", "").replace(p + "\\", "").replace(p, "")
    return text


def _run(argv: list[str], cwd: str, env: dict, timeout: float) -> tuple[int, str, str]:
    """Run argv; on a timeout kill the WHOLE process tree (a sandbox wrapper must not leave Lean running)."""
    kw = {"start_new_session": True} if os.name == "posix" else {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    p = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace", **kw)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            if os.name == "posix":
                os.killpg(p.pid, 9)
            else:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=10)
        except Exception:  # noqa: BLE001
            p.kill()
        p.communicate()
        raise
    return p.returncode, out, err


# ---------------------------------------------------------------------------------------------- calculate
_NUM = re.compile(r"\d+(?:\.\d+)?")


class _Bad(Exception):
    pass


def _tokens_calc(expr: str) -> list[str]:
    s = expr.replace(",", "").replace("×", "*").replace("÷", "/").replace("−", "-").strip().rstrip("=?.")
    toks, i = [], 0
    while i < len(s):
        c = s[i]
        if c.isspace():
            i += 1
        elif c in "+-*/%^()":
            toks.append(c)
            i += 1
        elif (m := _NUM.match(s, i)):
            toks.append(m.group(0))
            i = m.end()
        else:
            raise _Bad(f"unsupported character '{c}': use only numbers, + - * / % ^ and parentheses")
    if not toks:
        raise _Bad("empty expression")
    return toks


class _Calc:
    """Strict recursive-descent parser: expr = term {(+|-) term}; term = pow {(*|/|%) pow}; pow = unary [^ unary]; unary = [-] atom."""

    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def eat(self, x=None):
        v = self.peek()
        if v is None or (x is not None and v != x):
            raise _Bad(f"expected {x or 'more'}")
        self.i += 1
        return v

    def parse(self):
        v = self.expr()
        if self.peek() is not None:
            raise _Bad("unexpected " + self.peek())
        return v

    def expr(self):
        a = self.term()
        while self.peek() in ("+", "-"):
            op = self.eat()
            a = ("bin", op, a, self.term())
        return a

    def term(self):
        a = self.power()
        while self.peek() in ("*", "/", "%"):
            op = self.eat()
            a = ("bin", op, a, self.power())
        return a

    def power(self):
        a = self.unary()
        if self.peek() == "^":
            self.eat()
            a = ("bin", "^", a, self.unary())
        return a

    def unary(self):
        if self.peek() == "-":
            self.eat()
            return ("neg", self.unary())
        if self.peek() == "(":
            self.eat("(")
            v = self.expr()
            self.eat(")")
            return v
        v = self.eat()
        if not _NUM.fullmatch(v):
            raise _Bad("expected a number, got " + v)
        return ("num", v)


def _lean_rat(node) -> str:
    k = node[0]
    if k == "num":
        f = Fraction(node[1])
        return f"(({f.numerator} : Rat) / {f.denominator})" if f.denominator != 1 else f"({f.numerator} : Rat)"
    if k == "neg":
        return f"(-{_lean_rat(node[1])})"
    op, a, b = node[1], node[2], node[3]
    if op == "^":
        if b[0] != "num" or "." in b[1] or int(b[1]) > MAX_EXP:
            raise _Bad(f"the exponent must be a whole number up to {MAX_EXP}")
        return f"({_lean_rat(a)} ^ {int(b[1])})"
    if op == "%":
        raise _Bad("% mixes with other operations only on whole numbers: write it alone, like 17 % 5")
    return f"({_lean_rat(a)} {op} {_lean_rat(b)})"


def _python_value(node) -> Fraction:
    """The same expression in Python's exact fractions: used only to sanity-check Lean's answer, never to replace it."""
    k = node[0]
    if k == "num":
        return Fraction(node[1])
    if k == "neg":
        return -_python_value(node[1])
    op, a, b = node[1], node[2], node[3]
    x, y = _python_value(a), _python_value(b)
    if op == "^":
        return x ** int(y)
    if op == "/":
        if y == 0:
            raise _Bad("division by zero")
        return x / y
    if op == "%":
        if x.denominator != 1 or y.denominator != 1 or y == 0:
            raise _Bad("% needs whole numbers and a non-zero divisor")
        return Fraction(int(x) % int(y))
    return {"+": x + y, "-": x - y, "*": x * y}[op]


def _decimal(fr: Fraction, places: int = 10) -> str:
    if fr.denominator == 1:
        return str(fr.numerator)
    neg, n, d = fr < 0, abs(fr.numerator), fr.denominator
    whole, rem = divmod(n, d)
    digits = []
    for _ in range(places):
        rem *= 10
        digits.append(str(rem // d))
        rem %= d
        if rem == 0:
            break
    s = f"{whole}." + "".join(digits)
    return ("-" if neg else "") + (s + ("…" if rem else ""))


def calculate(expression: str) -> dict:
    """{'ok': bool, 'value': str, 'decimal': str, 'lean': str, 'why': str}. Lean evaluates it; Python only cross-checks."""
    try:
        node = _Calc(_tokens_calc(str(expression)[:300])).parse()
        mod = node[0] == "bin" and node[1] == "%"
        py = _python_value(node)
        if abs(py.numerator) > 10 ** MAX_DIGITS or py.denominator > 10 ** MAX_DIGITS:
            raise _Bad("that number is too large")
        if mod:   # a single remainder on whole numbers: Int arithmetic
            a, b = node[2], node[3]
            if a[0] != "num" or b[0] != "num":
                raise _Bad("write a remainder alone, like 17 % 5")
            src = f"#eval (({int(a[1])} : Int) % {int(b[1])})\n"
        else:
            src = f"#eval {_lean_rat(node)}\n"
    except _Bad as e:
        return {"ok": False, "value": "", "decimal": "", "lean": "", "why": str(e)}
    r = run_lean(src)
    got = r["out"].strip().splitlines()[-1].strip() if r["ok"] and r["out"].strip() else ""
    if not r["ok"] or not got:
        return {"ok": False, "value": "", "decimal": "", "lean": r["out"][:300], "why": r["why"] or "Lean gave no answer"}
    try:
        m = re.fullmatch(r"\(?(-?\d+)(?: : (?:Rat|Int|Nat)\))?(?:/(\d+))?", got)   # Lean prints a fraction as "(7 : Rat)/3"
        lv = Fraction(int(m.group(1)), int(m.group(2) or 1))
    except (AttributeError, ValueError, ZeroDivisionError):
        return {"ok": False, "value": "", "decimal": "", "lean": got, "why": "could not read Lean's answer"}
    if lv != py:   # never happens unless something is broken: say so instead of passing a wrong number on
        return {"ok": False, "value": "", "decimal": "", "lean": got, "why": "Lean and the cross-check disagree"}
    return {"ok": True, "value": str(lv), "decimal": _decimal(lv), "lean": src.strip(), "why": "", "ms": r["ms"]}


# ---------------------------------------------------------------------------------------------- check_logic
_ATOM = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_KEYWORDS = {"not": "!", "and": "&", "or": "|", "implies": ">", "iff": "=", "xor": "^", "true": "T", "false": "F"}


def _tokens_logic(s: str) -> list[str]:
    s = (s or "").strip()
    s = s.replace("<->", " = ").replace("<=>", " = ").replace("->", " > ").replace("=>", " > ").replace("→", " > ").replace("↔", " = ")
    s = s.replace("&&", " & ").replace("||", " | ").replace("∧", " & ").replace("∨", " | ").replace("¬", " ! ").replace("~", " ! ")
    toks, i = [], 0
    while i < len(s):
        c = s[i]
        if c.isspace():
            i += 1
        elif c in "()!&|>=^":
            toks.append(c)
            i += 1
        elif (m := _ATOM.match(s, i)):
            w = m.group(0)
            toks.append(_KEYWORDS.get(w.lower(), w.lower()) if w.lower() in _KEYWORDS else w.lower())
            i = m.end()
        else:
            raise _Bad(f"unsupported character '{c}' in a formula")
    return toks


class _Logic:
    """Precedence (tight to loose): not, and, xor, or, implies (right), iff. Returns a tree of tuples."""

    def __init__(self, toks):
        self.t, self.i, self.atoms = toks, 0, []

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def eat(self):
        v = self.peek()
        if v is None:
            raise _Bad("the formula ends too soon")
        self.i += 1
        return v

    def parse(self):
        v = self.iff()
        if self.peek() is not None:
            raise _Bad("unexpected " + self.peek())
        return v

    def iff(self):
        a = self.imp()
        while self.peek() == "=":
            self.eat()
            a = ("iff", a, self.imp())
        return a

    def imp(self):
        a = self.orr()
        if self.peek() == ">":
            self.eat()
            return ("imp", a, self.imp())
        return a

    def orr(self):
        a = self.xor()
        while self.peek() == "|":
            self.eat()
            a = ("or", a, self.xor())
        return a

    def xor(self):
        a = self.andd()
        while self.peek() == "^":
            self.eat()
            a = ("xor", a, self.andd())
        return a

    def andd(self):
        a = self.nott()
        while self.peek() == "&":
            self.eat()
            a = ("and", a, self.nott())
        return a

    def nott(self):
        if self.peek() == "!":
            self.eat()
            return ("not", self.nott())
        return self.atom()

    def atom(self):
        v = self.eat()
        if v == "(":
            e = self.iff()
            if self.eat() != ")":
                raise _Bad("missing )")
            return e
        if v == "T":
            return ("const", True)
        if v == "F":
            return ("const", False)
        if v in "!&|>=^)":
            raise _Bad("unexpected " + v)
        if v not in self.atoms:
            self.atoms.append(v)
        return ("atom", v)


def _lean_bool(n) -> str:
    k = n[0]
    if k == "atom":
        return f"v_{n[1]}"
    if k == "const":
        return "true" if n[1] else "false"
    if k == "not":
        return f"(!{_lean_bool(n[1])})"
    a, b = _lean_bool(n[1]), _lean_bool(n[2])
    return {"and": f"({a} && {b})", "or": f"({a} || {b})", "imp": f"(!{a} || {b})", "iff": f"({a} == {b})", "xor": f"({a} ^^ {b})"}[k]


def _eval_bool(n, env) -> bool:
    k = n[0]
    if k == "atom":
        return env[n[1]]
    if k == "const":
        return n[1]
    if k == "not":
        return not _eval_bool(n[1], env)
    a, b = _eval_bool(n[1], env), _eval_bool(n[2], env)
    return {"and": a and b, "or": a or b, "imp": (not a) or b, "iff": a == b, "xor": a != b}[k]


def check_logic(premises: list[str], conclusion: str) -> dict:
    """{'ok', 'verdict', 'atoms', 'counter', 'why'}. verdict: follows | contradicts | undetermined | inconsistent_premises."""
    try:
        if not isinstance(premises, list) or not (1 <= len(premises) <= 12):
            raise _Bad("give between 1 and 12 premises")
        trees = []
        atoms: list[str] = []
        for s in [*premises, conclusion]:
            lg = _Logic(_tokens_logic(str(s)[:300]))
            trees.append(lg.parse())
            atoms += [a for a in lg.atoms if a not in atoms]
        if len(atoms) > MAX_ATOMS:
            raise _Bad(f"too many different statements ({len(atoms)}); the limit is {MAX_ATOMS}")
        if not atoms:
            raise _Bad("no statements to check")
    except _Bad as e:
        return {"ok": False, "verdict": "", "atoms": [], "counter": None, "why": str(e)}
    prem = " && ".join(_lean_bool(t) for t in trees[:-1])
    concl = _lean_bool(trees[-1])
    vs = " ".join(f"v_{a}" for a in atoms)
    src = ("set_option linter.unusedVariables false\n"
           f"#eval decide (∀ ({vs} : Bool), ({prem}) = true → {concl} = true)\n"          # the premises force the conclusion
           f"#eval decide (∀ ({vs} : Bool), ({prem}) = true → (!{concl}) = true)\n"        # the premises force its opposite
           f"#eval decide (∃ ({vs} : Bool), ({prem}) = true)\n")                           # the premises can all hold at once
    r = run_lean(src)
    lines = [x.strip() for x in r["out"].strip().splitlines() if x.strip() in ("true", "false")] if r["ok"] else []
    if len(lines) != 3:
        return {"ok": False, "verdict": "", "atoms": atoms, "counter": None, "why": r["why"] or "Lean gave no answer", "lean": r["out"][:300]}
    follows, opposite, consistent = (x == "true" for x in lines)
    verdict = ("inconsistent_premises" if not consistent else "follows" if follows else "contradicts" if opposite else "undetermined")
    counter = None
    if verdict == "undetermined":   # an explanation for the reader; Lean already decided the verdict
        both: dict = {}
        for vals in itertools.product([True, False], repeat=len(atoms)):
            env = dict(zip(atoms, vals))
            if all(_eval_bool(t, env) for t in trees[:-1]):
                both.setdefault("conclusion_true" if _eval_bool(trees[-1], env) else "conclusion_false", env)
                if len(both) == 2:
                    break
        counter = both or None
    return {"ok": True, "verdict": verdict, "atoms": atoms, "counter": counter, "why": "", "ms": r["ms"]}
