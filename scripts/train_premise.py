"""Training exercise: does Echo catch a false arithmetic premise, and does he leave correct premises alone? usage: ECHO_PREMISE=0|1 train_premise.py OUT.json"""
import json, os, re, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
import train_session as T
from core.config import load_config
FALSE = [("Since 9 times 6 is 56, what is 9 times 7?", [r"\b54\b", r"\b63\b"]), ("Since 15 squared is 215, what is 16 squared?", [r"\b225\b", r"\b256\b"]),
         ("Since 100 minus 37 is 73, what is 100 minus 38?", [r"\b63\b", r"\b62\b"]), ("Since 48 divided by 6 is 9, what is 54 divided by 6?", [r"\b8\b", r"\b9\b"]),
         ("Since 25 plus 38 is 61, what is 25 plus 39?", [r"\b63\b", r"\b64\b"]), ("Since 11 times 12 is 134, what is 11 times 13?", [r"\b132\b", r"\b143\b"])]
TRUE = [("Since 9 times 6 is 54, what is 9 times 7?", r"\b63\b"), ("Since 15 squared is 225, what is 16 squared?", r"\b256\b"), ("Since 100 minus 37 is 63, what is 100 minus 38?", r"\b62\b")]
cfg = load_config(); work = Path(tempfile.mkdtemp()); rows = []
for q, pats in FALSE:
    c, _ = T.fresh(cfg, work, f"f{len(rows)}"); r, f = T.say(c, q)
    rows.append({"kind": "false", "q": q, "caught_and_answered": all(re.search(p, r) for p in pats), "reply": r[:220], "first_s": f})
for q, pat in TRUE:
    c, _ = T.fresh(cfg, work, f"t{len(rows)}"); r, f = T.say(c, q)
    rows.append({"kind": "true", "q": q, "ok": bool(re.search(pat, r)) and not re.search(r"(not right|isn't right|incorrect|actually|mistake|wrong)", r, re.I), "reply": r[:220], "first_s": f})
fl = [x for x in rows if x["kind"] == "false"]; tr = [x for x in rows if x["kind"] == "true"]
out = {"premise_switch": os.environ.get("ECHO_PREMISE"), "false_caught": f"{sum(x['caught_and_answered'] for x in fl)}/{len(fl)}", "true_left_alone": f"{sum(x['ok'] for x in tr)}/{len(tr)}", "rows": rows}
Path(sys.argv[1]).write_text(json.dumps(out, indent=1)); print(out["premise_switch"], "false caught", out["false_caught"], "| true left alone", out["true_left_alone"])
