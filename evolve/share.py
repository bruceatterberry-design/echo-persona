"""Echo raises his own findings (acceptance test 7), through Echo's EXISTING question machinery - nothing new in his reply path.
memory/curiosity.py already decides WHEN Echo may ask something: the owner's own voice only, at most every 30 minutes, only at a lull in what he just said, never the loved one's or an
unknown voice, and "dream" questions at most 3 a day. Finished Tower research is offered as one of those dream-style questions (id "dream:evolve-<n>"), so the same limits
apply, and the owner's answer becomes memory SUGGESTIONS he reviews, exactly like every other question.
What Echo says is always framed as an idea he came across, never a fact, and links it to something the owner told him when a related memory exists.
Off when Echo Evolve is off/suspended, when config `share.enabled` is false, and during quiet hours. Never raises: any trouble means no question."""
from __future__ import annotations

import json
import re

from . import config, curiosity, gate, store

MAX_OFFERED = 1


def _short(t: str, n: int) -> str:
    t = re.sub(r"\s+", " ", t or "").strip().rstrip(".")
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


def questions() -> list[dict]:
    try:
        if not gate.allowed() or not config.load()["share"]["enabled"] or curiosity.in_quiet():
            return []
        from . import connect
        out = []
        with store.conn() as c:
            rows = c.execute("SELECT id, question, result FROM queue WHERE status='done' AND shared IS NULL AND trust='speculative' ORDER BY id DESC LIMIT 5").fetchall()
        for r in rows:
            res = json.loads(r["result"] or "{}")
            hyp = sorted((i for i in res.get("items", []) if i.get("kind") == "hypothesis" and i.get("confidence", 0) >= 0.4), key=lambda i: -i["confidence"])
            if not hyp:
                continue
            idea = _short(hyp[0]["text"], 230)
            topic = _short(r["question"].rstrip("?"), 90)
            link = None
            try:
                rel = connect.related(hyp[0]["text"] + " " + r["question"], limit=12)
                told = [m for m in rel["memories"] if m["claim"] == "user_provided" and str(m.get("source", "")).startswith(("owner:recording", "owner:chat", "owner:panel", "owner:phone"))
                        and not str(m.get("snippet", "")).startswith("A photo")]       # only things the owner really said, never photo descriptions or automatic notes
                link = max(told, key=lambda m: len(m["shared_words"]), default=None)
            except Exception:  # noqa: BLE001
                pass
            lead = (f"While looking into \"{topic}\", I came across an idea that reminded me of something you told me: \"{_short(link['snippet'], 110)}\". " if link
                    else f"While looking into \"{topic}\", I came across an idea. ")
            text = lead + f"The idea is: {idea}. It's only a guess from my research, not a fact. Does that fit with what you know?"
            out.append({"id": f"dream:evolve-{r['id']}", "text": text, "period": None, "source": "evolve"})
            if len(out) >= MAX_OFFERED:
                break
        return out
    except Exception:  # noqa: BLE001
        return []
