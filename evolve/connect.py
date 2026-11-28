"""Connecting new information to what Echo already knows (brief example: a new paper -> related concepts -> an earlier discussion with the owner). Read-only, no model call:
  entities   names/aliases from Echo's people-places-things table that appear in the new text
  memories   existing memories that share its content words (Echo's own full-text index, best matches first)
  discussions earlier outside-AI discussions on similar questions
  paths      how the matched entities connect to each other (evolve/graph.py, weakest-claim labelled)
Nothing here changes memory. the loved one's school work and forgotten memories are excluded."""
from __future__ import annotations

import re

from core import privacy

from . import graph, ro, store

STOP = set("""about above after again against also because been before being below between both could does doing during each from further have having here into itself just more most much
only other over same should some such than that their them then there these they this those through under until very were what when where which while will with would your""".split())


def _words(t: str) -> list[str]:
    return [w for w in re.findall(r"[a-z][a-z'-]{3,}", (t or "").lower()) if w not in STOP]


def related(text: str, limit: int = 6, db_path=None) -> dict:
    g = graph.Graph(db_path)
    try:
        low = " " + re.sub(r"\s+", " ", text.lower()) + " "
        ents = []
        for r in g.db.execute("SELECT e.id, e.name, e.type, e.mentions FROM entities e ORDER BY e.mentions DESC"):
            n = r["name"].lower()
            if len(n) >= 3 and not privacy.is_private(r["name"]) and re.search(r"(?<![a-z])" + re.escape(n) + r"(?![a-z])", low):
                ents.append({"id": r["id"], "name": r["name"], "type": r["type"]})
        for r in g.db.execute("SELECT a.alias, e.id, e.name, e.type FROM aliases a JOIN entities e ON e.id=a.entity_id"):
            if len(r["alias"]) >= 3 and re.search(r"(?<![a-z])" + re.escape(r["alias"].lower()) + r"(?![a-z])", low) and r["id"] not in {e["id"] for e in ents} and not privacy.is_private(r["name"]):
                ents.append({"id": r["id"], "name": r["name"], "type": r["type"]})
        ws = list(dict.fromkeys(_words(text)))[:12]
        mems = []
        if ws:
            q = " OR ".join(f'"{w}"' for w in ws)
            try:
                rows = g.db.execute("SELECT m.id, m.content, m.status, m.source, m.told_by, bm25(memories_fts) AS s FROM memories_fts JOIN memories m ON m.id=memories_fts.rowid "
                                    "WHERE memories_fts MATCH ? AND m.hidden IS NULL AND m.kind NOT IN ('summary') ORDER BY s LIMIT ?", (q, limit * 3)).fetchall()
            except Exception:  # noqa: BLE001
                rows = []
            for r in rows:
                if privacy.is_private(r["content"]):
                    continue
                shared = sorted(set(_words(r["content"])) & set(ws))
                if shared:
                    mems.append({"memory_id": r["id"], "shared_words": shared[:5], "snippet": r["content"][:140], "claim": "user_provided" if (r["status"] == "confirmed" and r["told_by"]) else "inferred",
                                 "source": r["source"]})
        mems = mems[:limit]
        paths_ = []
        for i, a in enumerate(ents[:5]):
            for b in ents[i + 1:5]:
                p = g.path(a["id"], b["id"], 3)
                if p:
                    paths_.append({"from": a["name"], "to": b["name"], "claim": p["claim"], "via": [h["via"] for h in p["hops"]]})
    finally:
        g.close()
    tw = set(_words(text))
    disc = []
    try:
        with store.conn() as c:
            for r in c.execute("SELECT id, question, created FROM discussions ORDER BY id DESC LIMIT 100"):
                qw = set(_words(r["question"]))
                if qw and len(tw & qw) / len(tw | qw) >= 0.12:
                    disc.append({"discussion_id": r["id"], "question": r["question"][:140], "overlap": round(len(tw & qw) / len(tw | qw), 2)})
    except Exception:  # noqa: BLE001
        pass
    return {"entities": ents[:8], "memories": mems, "paths": paths_[:4], "discussions": disc[:3], "label": "connections are suggestions found by shared words and names; none is verified"}
