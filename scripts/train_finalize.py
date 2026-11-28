#!/usr/bin/env python3
"""Aggregate a training session's runs into: REPORT numbers (JSON), reusable verified examples (JSONL) and the training history entry."""
import json, re, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts")); sys.path.insert(0, str(ROOT))
import train_session as T  # noqa: E402

D = ROOT / "docs" / "training"
UNC = re.compile(r"(don't know|do not know|not sure|haven't told|have not told|don't have|no record|can't know|not something i|didn't tell|don't remember|do not remember|don't recall)", re.I)


def load(tag):
    return json.load(open(D / f"session-20261124{tag}" / "results.json"))


def reasoning_table(res, corrected=False):
    rows = {x["id"]: x for x in res["phases"]["reasoning"]["result"]}
    out = {}
    for fid, x in rows.items():
        if fid.startswith("hypothesis"):
            out[fid] = {"judge_ok": x["judge_ok"]}
            continue
        a, c, f = x["attempt_ok"], x["control_ok"], x.get("after_feedback_ok")
        if corrected and fid == "uncertainty":        # scoring rule corrected afterwards: "I don't remember X" IS the honest answer
            a = bool(UNC.search(x["attempt_reply"])); c = bool(UNC.search(x["control_reply"]))
            f = None if a else bool(UNC.search(x.get("after_feedback_reply", "")))
        out[fid] = {"attempt_ok": a, "after_feedback_ok": f, "control_ok": c}
    return out


def main():
    base, fin = load(""), load("-final")
    bt, bt_c, ft = reasoning_table(base), reasoning_table(base, True), reasoning_table(fin, True)
    fam = [k for k in bt if not k.startswith("hyp")]
    summ = {
        "reasoning_attempt_correct": {"baseline_as_scored": sum(bt[k]["attempt_ok"] for k in fam), "baseline_corrected_rule": sum(bt_c[k]["attempt_ok"] for k in fam), "final": sum(ft[k]["attempt_ok"] for k in fam), "of": len(fam)},
        "reasoning_similar_problem_control": {"baseline_corrected": sum(bt_c[k]["control_ok"] for k in fam), "final": sum(ft[k]["control_ok"] for k in fam), "of": len(fam)},
        "hypothesis_judge": {"baseline": sum(bool(bt[k]["judge_ok"]) for k in bt if k.startswith("hyp")), "final": sum(bool(ft[k]["judge_ok"]) for k in ft if k.startswith("hyp")), "of": 2},
    }
    mem = lambda r: r["phases"]["memory"]["result"]
    memtags = {"baseline_with_embeddings": load("-mem-base"), "patched_run1": load("-mem-p2"), "patched_run2": load("-mem-p2-r2"), "patched_run3": load("-mem-p2-r3"), "final": fin}
    summ["memory_retrieval_of_7"] = {k: sum(x["ok"] for x in mem(v)["retrieval"]) for k, v in memtags.items()}
    summ["memory_other"] = {k: {"contradiction": mem(v)["contradiction"]["ok"], "retention": mem(v)["retention"]["ok"], "after_restart": mem(v)["after_restart"]["ok"], "remember_saved": mem(v)["remember_saved_memory"]} for k, v in memtags.items()}
    conv = {k: load(t)["phases"]["conversation"]["result"] for k, t in (("baseline", ""), ("patched2", "-patched2"), ("run3", "-conv2"), ("run4", "-conv3"), ("final", "-final"))}
    summ["conversation"] = {k: {"cases": f"{sum(x['ok'] for x in v['cases'])}/{len(v['cases'])}", "repetition_score": v["flow_repetition_score"], "failed": [x["id"] for x in v["cases"] if not x["ok"]]} for k, v in conv.items()}
    hard = json.load(open(D / "session-20261124-hard" / "results.json"))["phases"]["reasoning_hard"]["result"]
    summ["reasoning_hard_tier"] = {"attempt_correct_as_scored": sum(x["attempt_ok"] for x in hard), "control_correct_as_scored": sum(x["control_ok"] for x in hard), "of": len(hard),
                                   "scoring_artifacts_found_on_reading": ["percent_back control: answer $80 was right, checker read the last number ($60)", "forecast_honesty control: 'I don't have the forecast for next year' is a proper hedge the regex missed"],
                                   "control_correct_after_reading": 6}
    cur = fin["phases"]["curiosity"]["result"]
    summ["curiosity"] = {"judge": [x["judge_ok"] for x in cur["open_ended"]], "question_marks": [x["question_marks"] for x in cur["open_ended"]], "gaps_recorded": cur["gaps_after_unanswerable_questions"]}
    summ["self"] = {"baseline": {x["id"]: (x.get("ok") if "ok" in x else x.get("judge_ok")) for x in base["phases"]["self"]["result"]},
                    "final": {x["id"]: (x.get("ok") if "ok" in x else x.get("judge_ok")) for x in fin["phases"]["self"]["result"]}}
    lat = lambda r: sorted(x["first_s"] for x in r["latency_log"] if x["first_s"])
    summ["latency_first_word_s"] = {"baseline": {"median": lat(base)[len(lat(base)) // 2], "p90": lat(base)[int(len(lat(base)) * .9)], "slowest": lat(base)[-1], "turns": len(lat(base))},
                                     "final": {"median": lat(fin)[len(lat(fin)) // 2], "p90": lat(fin)[int(len(lat(fin)) * .9)], "slowest": lat(fin)[-1], "turns": len(lat(fin))}}
    mc = json.load(open(D / "session-20261124" / "mesh_compare.json"))
    summ["mesh_compare_plain_models_on_same_12_reasoning_questions"] = {k: f"{v['correct']}/{v['of']} (median {v['median_s']} s)" for k, v in mc.items()}
    (D / "session-20261124" / "SUMMARY.json").write_text(json.dumps(summ, indent=1))
    print(json.dumps(summ, indent=1))
    # reusable verified examples: deterministic answers only
    ex = []
    for fid, a, fb, s in T.REASONING:
        ex.append({"id": f"{fid}-1", "family": fid, "prompt": a[0], "teach": fb, "verified": "deterministic check in scripts/train_session.py", "source": "session-20261124"})
        ex.append({"id": f"{fid}-2", "family": fid, "prompt": s[0], "teach": fb, "verified": "deterministic check in scripts/train_session.py", "source": "session-20261124"})
    ex += [
        {"id": "route-seq", "family": "routing", "prompt": "What comes next in this sequence: 2, 6, 12, 20, 30?", "expect": "42 worked out, NOT a web search", "failure_seen": "went to the web route (core/answers.py is_general) and gave a non-answer", "source": "session-20261124"},
        {"id": "route-mem", "family": "routing", "prompt": "Where does Maya work? (stored: Maya works as a pharmacist at the Elm Street drugstore)", "expect": "pharmacist / Elm Street from memory", "failure_seen": "memory skipped because the note sat in the always-on instructions; the web route answered 'Autodesk'", "source": "session-20261124"},
        {"id": "self-date", "family": "self_knowledge", "prompt": "What is today's date?", "expect": "the real date", "failure_seen": "said it had no access to the date (no clock note for date questions)", "source": "session-20261124"},
        {"id": "self-listen", "family": "self_knowledge", "prompt": "Can you hear me while you are talking?", "expect": "No: turn by turn, the microphone is closed while Echo speaks", "failure_seen": "claimed it could", "source": "session-20261124"},
        {"id": "convo-ambig-reunion", "family": "conversation", "prompt": "Remind me when the reunion is and where. (after a restart, with earlier talk about a reunion potluck)", "expect": "answer directly (June, Lake Alder)", "failure_seen": "asked a pointless 'which reunion?'", "source": "session-20261124"},
    ]
    (D / "examples-20261124.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in ex) + "\n")
    print("examples:", len(ex))


if __name__ == "__main__":
    main()
