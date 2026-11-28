"""Replay the emoji guard (core/schema.py emoji_policy + EmojiFilter) over Echo's real recent replies. Read-only. Shows what share would keep an emoji.
    .venv/bin/python scripts/replay_emoji.py [--n 300]"""
import re, sqlite3, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from core.schema import EMOJI_RE, EmojiFilter, emoji_policy
n = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else 300
db = sqlite3.connect(f"file:{ROOT / 'data/memory.sqlite'}?mode=ro", uri=True)
rows = db.execute("select role, content from turns order by id desc limit ?", (n * 2 + 2,)).fetchall()[::-1]
pairs = [(rows[i][1], rows[i + 1][1]) for i in range(len(rows) - 1) if rows[i][0] == "user" and rows[i + 1][0] == "assistant"]
sim, before, after, shown = [], 0, 0, []
for user, reply in pairs:
    has = bool(EMOJI_RE.search(reply)); before += has
    k, avoid = emoji_policy(sim, user); out = EmojiFilter(k, avoid).feed(reply); sim.append(out)
    after += bool(EMOJI_RE.search(out))
    if has and not EMOJI_RE.search(out) and len(shown) < 6: shown.append((user[:60], reply[-90:], out[-90:]))
print(f"{len(pairs)} real replies: emoji before {before/len(pairs):.0%} -> with guard {after/len(pairs):.0%}")
for u, a, b in shown: print(f"\nuser: {u!r}\n was: {a!r}\n now: {b!r}")
