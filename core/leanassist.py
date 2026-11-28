"""Lean 4 assist (Evolution: "check it exactly"): when a message needs arithmetic or a logic check, Echo gets a verified result.

How it works, in order:
  1. wants(text)       a cheap rule: does this message look like arithmetic, "does this follow / is there a contradiction", or a proof?
  2. formalize(...)    a small SIDE request to the same local model with a short fixed prompt (so it is cached on its own and
                       Echo's own prompt and cache are untouched): it writes ONLY the arithmetic expression, or the logic
                       premises and conclusion, as JSON. Nothing else it says is used.
  3. core/lean.py      calculate() or check_logic() builds the Lean program itself (the model's text is parsed by a strict
                       grammar, never run as code) and Lean 4 gives the answer.
  4. note(...)         the verified result becomes a one-time note on the message. Echo says it in his own words.
  code              "write it in Lean and check it" (a proof, or a small function with a test): the model writes the code, run_lean() compiles
                    it under the guard and the sandbox, and Lean's errors go back to the model for up to 2 rounds. Echo only ever claims
                    what Lean accepted; after the failed rounds he says he could not get it to check.
If anything fails (no Lean, the formalization does not parse, Lean times out) there is simply no note: Echo answers as before.

Honesty: Lean checks the arithmetic and the logic of what was written down. Whether the written statements say what the
person's sentences say is still the model's job, so the note says "as I wrote it down" and Echo keeps his common sense.
Rules and a local model only; no network; nothing about the person leaves this computer.
EXCEPTION (opt-in, off by default, core/meshoffload.py): with config/meshoffload.json {"enabled": true}, step 2 may be answered by one of the owner's
OWN Echo Mesh computers on the home network. Text that names anyone Echo knows, or mentions school or contact details, never goes; any
problem falls back to the local model exactly as before.
"""
from __future__ import annotations

import json
import logging
import re

import httpx

try:
    from core import lean
except ImportError:   # the standalone package keeps lean.py next to this file
    import lean

log = logging.getLogger("echo.lean")

_NUMW = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|forty|fifty|hundred|thousand|half|quarter|dozen)"
_ARITH = [
    re.compile(r"\d+(?:\.\d+)?\s*(?:[-+*/x×÷^%]|times|plus|minus|divided by|over|to the power)\s*\$?\d", re.I),
    re.compile(r"\b(?:times|plus|minus|divided by|multiplied by|squared|cubed|remainder|percent|per ?cent|sum of|product of|"
               r"how many|how much|change|total|each|average|per)\b.*\d|\d.*\b(?:times|plus|minus|divided by|multiplied by|squared|"
               r"cubed|remainder|percent|%|sum of|product of|how many|how much|change|total|each|per)\b", re.I),
    re.compile(r"\bwhat(?:'s| is)\s+\d[\d,.]*\s*(?:x|times|plus|minus|\+|-|\*|/|%)", re.I),
]
_LOGIC = re.compile(r"\b(?:contradict\w*|inconsisten\w*|does (?:that|this|it) (?:follow|mean)|follows? from|logically|"
                    r"therefore|implies|must (?:be|have)|which of (?:these|them)|if .{3,80} then .{3,80}\?|"
                    r"is (?:it|that) (?:true|possible|consistent)|can both be true|who is the (?:tallest|shortest|oldest|youngest)|"
                    r"older than|taller than|shorter than|younger than)\b", re.I)
_PROOF = re.compile(r"\b(?:prove|theorem|lean ?4?|verify (?:this|the) (?:function|code|claim))\b", re.I)


_CODE = re.compile(r"\b(?:lean ?4?|prove (?:that|this|it)|theorem|(?:write|make|give me) (?:me )?(?:a |an |the )?(?:small |short |simple )?"
                   r"(?:proof|lean (?:function|program|proof))|verify (?:this|the|that) (?:proof|claim|theorem))\b", re.I)


def wants(text: str) -> str | None:
    """'code' | 'arithmetic' | 'logic' | None. Cheap, rules only; false positives cost a second or two and add no note."""
    t = text or ""
    if len(t) > 700:
        return None
    if _CODE.search(t):
        return "code"
    if _LOGIC.search(t):
        return "logic"
    if any(rx.search(t) for rx in _ARITH) and re.search(r"\d|\b" + _NUMW + r"\b", t, re.I):
        return "arithmetic"
    return None


SYSTEM = """You translate a question into a form a calculator or logic checker can verify. Reply with JSON only.

kind "arithmetic": put ONLY the arithmetic in "expression": numbers and + - * / % ^ and parentheses. Write "15 percent of 240" as 0.15*240, "a third of 90" as 90/3, money without the $ sign. Work out nothing yourself.
kind "logic": give "premises" (a list of formulas) and one "conclusion" formula (the thing being asked). Name each plain statement with a short lowercase word with underscores (rain, cancelled, tom_dog_brown). Operators: ! (not)  & (and)  | (or)  -> (implies)  <-> (iff), with parentheses. Add every everyday fact that links the statements as its own extra premise (for example "has_brother -> has_sibling"). For "is there a contradiction", put the statements in premises and "false" as the conclusion.
kind "none": the question is neither.

Examples:
Q: A box holds 12 eggs. I have 7 boxes and break 5 eggs. How many are left?
{"kind":"arithmetic","expression":"12*7-5","premises":[],"conclusion":""}
Q: What is 18 percent of 250?
{"kind":"arithmetic","expression":"0.18*250","premises":[],"conclusion":""}
Q: If the shop opens at nine, Sam arrives early. Sam did not arrive early. Did the shop open at nine?
{"kind":"logic","expression":"","premises":["shop_opens -> sam_early","!sam_early"],"conclusion":"shop_opens"}
Q: 'Anna has no pets. Anna feeds her dog every day.' Is there a contradiction?
{"kind":"logic","expression":"","premises":["anna_no_pets","anna_feeds_dog","anna_has_dog -> !anna_no_pets","anna_feeds_dog -> anna_has_dog"],"conclusion":"false"}
Q: Tell me about your garden.
{"kind":"none","expression":"","premises":[],"conclusion":""}"""

SCHEMA = {"type": "object", "properties": {
    "kind": {"type": "string", "enum": ["arithmetic", "logic", "none"]},
    "expression": {"type": "string"},
    "premises": {"type": "array", "items": {"type": "string"}},
    "conclusion": {"type": "string"}}, "required": ["kind", "expression", "premises", "conclusion"]}


def _formalize_mesh(text: str) -> dict | None:
    """Step 2 on the owner's own Mesh computers, when switched on and the text is not private. None = do it locally."""
    try:
        from core.meshoffload import offload
    except ImportError:
        return None
    if not offload.enabled():
        return None
    why = offload.private(text)
    if why:
        offload._count("kept_home")
        log.info("lean offload: kept at home (%s)", why)
        return None
    reply = offload.generate("lean_formalize", SYSTEM + "\n\nQ: " + text.strip()[:600] + "\nReply with the JSON object only.")
    if not reply:
        return None
    try:
        d = json.loads(reply[reply.index("{"): reply.rindex("}") + 1])
    except ValueError:
        offload._count("fallback_bad_json")
        return None
    if not (isinstance(d, dict) and d.get("kind") in ("arithmetic", "logic", "none")):
        offload._count("fallback_bad_json")
        return None
    return d


def formalize(host: str, model: str, text: str, timeout: float = 40.0) -> dict | None:
    """One short side request. Returns the parsed JSON or None. Blocking: call it in a thread."""
    if (via_mesh := _formalize_mesh(text)) is not None:
        return via_mesh
    body = {"model": model, "stream": False, "think": False, "format": SCHEMA, "keep_alive": "30m",
            "options": {"temperature": 0, "num_predict": 260},
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "Q: " + text.strip()[:600]}]}
    try:
        r = httpx.post(host.rstrip("/") + "/api/chat", json=body, timeout=timeout)
        r.raise_for_status()
        d = json.loads(r.json()["message"]["content"])
        return d if isinstance(d, dict) and d.get("kind") in ("arithmetic", "logic", "none") else None
    except Exception as e:  # noqa: BLE001  (a side check must never break a reply)
        log.warning("lean formalize failed: %s", type(e).__name__)
        return None


def check(parsed: dict | None) -> dict | None:
    """Run the formalization through Lean. {'kind', 'ok', ...} or None when there is nothing to say."""
    if not parsed or parsed.get("kind") == "none":
        return None
    if parsed["kind"] == "arithmetic":
        r = lean.calculate(str(parsed.get("expression", "")))
        return {"kind": "arithmetic", "expr": str(parsed.get("expression", ""))[:120], **r}
    prem = parsed.get("premises") if isinstance(parsed.get("premises"), list) else []
    concl = str(parsed.get("conclusion", "")).strip()
    if not prem or not concl:
        return None
    r = lean.check_logic([str(p) for p in prem], concl)
    return {"kind": "logic", "premises": [str(p)[:100] for p in prem][:12], "conclusion": concl[:100], **r}


CODE_SYSTEM = """You write small, correct Lean 4 programs and proofs. Reply with JSON only: {"code": "<the complete Lean 4 file>"}.
Rules: core Lean 4 only (NO import lines, no Mathlib). Use `def` for functions, `theorem` or `example` for claims, `#eval` to show results.
Prove with `by decide` (small finite facts), `by omega` (linear arithmetic on Nat/Int), `by simp`, `rfl`, or `by induction n with ...` for
facts about all n. No `sorry`, no IO, no `main`, no macros or attributes. Keep it short (under 25 lines). If the question names a
function, define it and also check it with `#eval` or an `example`.
Use `#eval` only on functions or values, never on a theorem or an example. Core Lean pitfalls: write `Nat` and `Int` (there is no ℕ or ℤ); give every theorem a NEW name starting with `my_` (names like mul_one, add_zero,
reverse already exist and clash); for facts about Bool values use `by decide` or `by cases a <;> cases b <;> rfl`, not `by simp`; there are no
Mathlib lemmas (no le_total, no linarith): use `omega` for Nat/Int inequalities, e.g. `by omega` for `max2 a b >= a` after `unfold max2; split <;> omega`
or write the function with `if a >= b then a else b` and `by unfold max2; split <;> omega`; for facts about all lists use `induction l with | nil => simp | cons x xs ih => simp [ih]`
and state helper lemmas first (for example my_rev_append) when the goal needs them; write list functions with `List Nat` unless a type variable is needed.
If you are shown Lean's error messages from your last try, fix exactly those errors and send the whole file again."""
CODE_SCHEMA = {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}
CODE_ROUNDS = 2   # measured: a third round recovered 0 of 9 failures and only added 10-20 s of waiting


def write_code(host: str, model: str, text: str, previous: str = "", errors: str = "", timeout: float = 60.0) -> str | None:
    """One side request: Lean code for the question (or a fix for the last errors). Blocking: call it in a thread."""
    user = "Q: " + text.strip()[:600]
    if previous:
        user += "\n\nYour last file:\n" + previous[:1800] + "\n\nLean said:\n" + errors[:900] + "\n\nFix it."
    body = {"model": model, "stream": False, "think": False, "format": CODE_SCHEMA, "keep_alive": "30m",
            "options": {"temperature": 0, "num_predict": 700},
            "messages": [{"role": "system", "content": CODE_SYSTEM}, {"role": "user", "content": user}]}
    try:
        r = httpx.post(host.rstrip("/") + "/api/chat", json=body, timeout=timeout)
        r.raise_for_status()
        c = json.loads(r.json()["message"]["content"]).get("code")
        return c if isinstance(c, str) and c.strip() else None
    except Exception as e:  # noqa: BLE001
        log.warning("lean write_code failed: %s", type(e).__name__)
        return None


def code_loop(host: str, model: str, text: str, writer=write_code, runner=None, rounds: int = CODE_ROUNDS) -> dict:
    """Write, check, fix: up to `rounds` tries. {'kind':'code','ok','code','out','rounds','why'}. Echo may claim only what ok says."""
    runner = runner or lean.run_lean
    code, errors, last = "", "", {"out": "", "why": ""}
    for n in range(1, rounds + 1):
        new = writer(host, model, text, code, errors) if n > 1 else writer(host, model, text)
        if not new:
            return {"kind": "code", "ok": False, "code": code, "out": errors, "rounds": n - 1, "why": "the model gave no code"}
        code = new
        last = runner(code)
        if last["ok"]:
            return {"kind": "code", "ok": True, "code": code, "out": last["out"].strip()[:400], "rounds": n, "why": ""}
        errors = (last["why"] + "\n" + last["out"]).strip()
        if last["why"].startswith(("refused", "Lean 4 is not available", "no sandbox")):
            break          # a refusal will not get better by asking again with the same errors
    return {"kind": "code", "ok": False, "code": code, "out": errors[:400], "rounds": n, "why": last["why"] or "Lean rejected it"}


_VERDICT = {
    "follows": "the conclusion follows from the premises",
    "contradicts": "the premises force the OPPOSITE of the conclusion",
    "undetermined": "the premises do not settle it: the conclusion could be true or false",
    "inconsistent_premises": "the premises contradict each other, so they cannot all be true together (there is a contradiction)",
}


def note(res: dict | None) -> str:
    """The one-time note for the message, or '' when the check did not give a usable result."""
    if res and res.get("kind") == "code":
        if res["ok"]:
            shown = f" Lean printed: {res['out']}." if res["out"] else ""
            return (f"[Checked with Lean 4 (round {res['rounds']} of {CODE_ROUNDS}): I wrote this and Lean accepted it.{shown} The code:\n"
                    f"{res['code'][:900]}\nI explain in plain words what it does and offer to show the code. I claim nothing beyond "
                    "what Lean accepted.]")
        return (f"[I tried to write this in Lean 4 and check it, but after {res['rounds']} tries Lean still rejected it ({res['why']}). I say "
                "plainly that I could not get it to check, and I do not claim that it works.]")
    if not res or not res.get("ok"):
        return ""
    if res["kind"] == "arithmetic":
        dec = res["decimal"]
        shown = res["value"] if dec == res["value"] else f"{res['value']} (about {dec})"
        return (f"[Checked exactly with Lean 4: {res['expr']} = {shown}. I use this result and do not redo the sum; I explain it "
                "in my own words and keep the units and the question in mind.]")
    return (f"[Checked with Lean 4 on the statements as I wrote them down ({', '.join(res['atoms'])}): {_VERDICT[res['verdict']]}. "
            "Lean checks the logic, not whether the statements say what was said, so I use my common sense too. I answer plainly, "
            "in my own words, with the reason.]")
