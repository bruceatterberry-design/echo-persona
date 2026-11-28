"""Echo evaluation suite (Evolution roadmap item 2): 115 fixed items through Echo's REAL reply pipeline.

Each item runs in a fresh app on its own copy of the memory database, with the made-up memories added (live data is
never touched). Scoring is by regex, fixed before any run (scripts/evalsuite_items.py). With --repeat N every item
runs N times and each category reports its mean and its lowest and highest run: a change smaller than that spread
is noise. Replies stay out of git (data/eval/); the summary goes to docs/bench/suite-<label>.json.

    .venv/bin/python scripts/evalsuite.py <label> [--repeat 1] [--only reason,mem,conv,social] [--env NAME=VALUE ...]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
os.chdir(ROOT)

from fastapi.testclient import TestClient  # noqa: E402

import evalsuite_items as S  # noqa: E402
from core import tools  # noqa: E402
from core.config import load_config  # noqa: E402
from core.llm import OllamaBackend  # noqa: E402
from core.server import create_app  # noqa: E402
from memory.store import Memory, MemoryStore  # noqa: E402


def template(src_db: Path, tmp: Path, cfg_host: str = "http://127.0.0.1:11434") -> Path:
    """A copy of the memory database with the made-up memories added and an empty conversation."""
    t = tmp / "template.sqlite"
    s, d = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True), sqlite3.connect(t)
    s.backup(d)
    s.close(), d.close()
    store = MemoryStore(t)
    store.clear_turns()
    for text in S.MADE_UP:
        store.save(Memory(content=text))
    # Live memories are embedded when saved; the made-up ones are inserted directly, so embed them here or the
    # by-meaning search can never find them (v1-first/repeat3: 4 memory items missed for that reason).
    from memory.embed import Embedder
    Embedder(cfg_host).index(store)
    store.db.close()
    return t


def run_item(cfg, tpl: Path, item: dict) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="suite-"))
    try:
        s, d = sqlite3.connect(f"file:{tpl}?mode=ro", uri=True), sqlite3.connect(tmp / "memory.sqlite")
        s.backup(d)
        s.close(), d.close()
        backend = OllamaBackend(cfg.llm)
        c = TestClient(create_app(cfg, backend, MemoryStore(tmp / "memory.sqlite")))
        replies, firsts, err = [], [], None
        for m in item["turns"]:
            t, first, reply = time.perf_counter(), None, ""
            try:
                with c.websocket_connect("/ws") as ws:
                    ws.receive_json()
                    ws.send_json({"text": m, "speaker": "owner"})
                    while True:
                        x = ws.receive_json()
                        if x["type"] == "delta" and first is None:
                            first = time.perf_counter() - t
                        if x["type"] == "reply":
                            reply = x["text"]
                        if x["type"] == "error":
                            err = x.get("message")
                        if x["type"] == "state" and x["state"] == "idle":
                            break
            except Exception as e:  # noqa: BLE001  (recorded, never hidden)
                err = f"{type(e).__name__}: {e}"
            replies.append(reply)
            firsts.append(round(first, 2) if first else None)
        last = replies[-1] if replies else ""
        ok = bool(last) and bool(re.search(item["expect"], last, re.I)) and not (
            item["forbid"] and re.search(item["forbid"], last, re.I))
        return {"id": item["id"], "cat": item["cat"], "ok": ok, "error": err, "replies": replies, "first_s": firsts,
                "prompt_tokens": (backend.last_stats or {}).get("prompt_tokens")}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def group(cat: str) -> str:
    return cat.split("-")[0]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--db", default="data/memory.sqlite")
    ap.add_argument("--only", help="comma-separated groups or categories: reason, mem, conv, social, reason-contra, ...")
    ap.add_argument("--env", action="append", default=[], help="NAME=VALUE switches for this run (e.g. ECHO_NOTES_DIET=0)")
    a = ap.parse_args()
    for kv in a.env:
        k, v = kv.split("=", 1)
        os.environ[k] = v
    cfg = load_config()
    items = [i for i in S.ITEMS if not a.only or any(i["cat"] == o or i["cat"].startswith(o + "-") for o in a.only.split(","))]
    tmp = Path(tempfile.mkdtemp(prefix="suite-tpl-"))
    t0 = time.time()
    try:
        tpl = template(ROOT / a.db, tmp, cfg.llm.host)
        runs = []
        for rep in range(a.repeat):
            rows = []
            for n, item in enumerate(items):
                r = run_item(cfg, tpl, item)
                rows.append(r)
                print(f"rep{rep} {n + 1}/{len(items)} {r['id']}: {'ok' if r['ok'] else 'MISS'}"
                      + (f"  ERROR {r['error']}" if r["error"] else ""), flush=True)
            runs.append(rows)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    tool_rows = [{"id": i, "ok": tools.wants_tools(text) is want, "want": want} for i, text, want in S.TOOLS] if not a.only else []

    def scores(rows, key):
        out: dict[str, list[int]] = {}
        for r in rows:
            p = out.setdefault(key(r["cat"]), [0, 0])
            p[0] += r["ok"]
            p[1] += 1
        return out
    summary = {}
    for name, key in (("by_group", group), ("by_category", lambda c: c)):
        per_run = [scores(rows, key) for rows in runs]
        summary[name] = {k: {"of": per_run[0][k][1], "mean": round(statistics.mean(p[k][0] for p in per_run), 2),
                             "min": min(p[k][0] for p in per_run), "max": max(p[k][0] for p in per_run)}
                         for k in per_run[0]}
    totals = [sum(r["ok"] for r in rows) for rows in runs]
    firsts = [f for rows in runs for r in rows for f in r["first_s"] if f is not None]
    summary["model_items"] = {"of": len(items), "mean": round(statistics.mean(totals), 2), "min": min(totals), "max": max(totals)}
    summary["tools_rule"] = {"of": len(tool_rows), "passed": sum(t["ok"] for t in tool_rows),
                             "missed": [t["id"] for t in tool_rows if not t["ok"]]}
    summary["first_word_s"] = {"median": round(statistics.median(firsts), 2), "p90": round(sorted(firsts)[int(0.9 * (len(firsts) - 1))], 2)}
    summary["errors"] = sum(1 for rows in runs for r in rows if r["error"])
    missed: dict[str, int] = {}
    for rows in runs:
        for r in rows:
            if not r["ok"]:
                missed[r["id"]] = missed.get(r["id"], 0) + 1
    summary["missed_items"] = dict(sorted(missed.items()))
    out = {"label": a.label, "suite_version": S.VERSION, "model": cfg.llm.model, "at": time.strftime("%Y-%m-%d %H:%M"),
           "repeat": a.repeat, "env": a.env, "minutes": round((time.time() - t0) / 60, 1), "summary": summary}
    (ROOT / "data" / "eval").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "eval" / f"suite-{a.label}.json").write_text(json.dumps(out | {"runs": runs, "tools": tool_rows}, indent=1))
    (ROOT / "docs" / "bench" / f"suite-{a.label}.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
