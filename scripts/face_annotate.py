"""Put who Echo recognised into each photo's memory, so he stops asking "who is in it?" (Echo recognition, step 4, 2026-11-18).

    .venv/bin/python scripts/face_annotate.py            # dry run: show what would change
    .venv/bin/python scripts/face_annotate.py --apply    # write it

Only names the owner CONFIRMED (a label he typed or clicked) are written, never Echo's own guesses, and never strangers. The line is
"Recognised in it (by face, confirmed by the owner): the owner, the loved one." placed before "What the photo shows:"; running again replaces the line, so it follows any
change to the labels. Photos whose faces are not all named just list who IS named. Memory text changes through the normal edit path (history kept).
"""
from __future__ import annotations

import re
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
LINE = re.compile(r"\s*Recognised in it \(by face, confirmed by the owner\): [^.]*\.")


def names_by_photo(db: Path) -> dict[str, list[str]]:
    c = sqlite3.connect(db)
    out: dict[str, list[str]] = {}
    for photo, name in c.execute("""SELECT f.photo, p.name FROM faces f JOIN people p ON p.id=f.person WHERE f.source='photo' AND f.by='owner' AND p.name IS NOT NULL
                                    AND p.kind IN ('self','person') ORDER BY f.photo, f.x"""):
        if name not in out.setdefault(photo, []):
            out[photo].append(name)
    return out


def annotated(text: str, names: list[str]) -> str:
    clean = LINE.sub("", text)
    if not names:
        return clean
    line = f" Recognised in it (by face, confirmed by the owner): {', '.join(names)}."
    marker = " What the photo shows:"
    return clean.replace(marker, line + marker, 1) if marker in clean else clean + line


if __name__ == "__main__":
    from core.config import load_config
    from memory.store import MemoryStore
    cfg = load_config()
    store = MemoryStore(cfg.resolve(cfg.memory_db))
    names = names_by_photo(ROOT / "data" / "faces" / "faces.sqlite")
    changed = 0
    for sha, who in names.items():                                   # only memories whose text differs are written: re-running changes nothing, and a caption that rewrote a memory gets the line back
        row = store.db.execute("SELECT id, content FROM memories WHERE source=? AND hidden IS NULL", (f"photo:{sha[:16]}",)).fetchone()
        if not row:
            continue
        new = annotated(row[1], who)
        if new != row[1]:
            changed += 1
            if "--apply" in sys.argv:
                store.update(row[0], _action="edit", _by="identity:faces", content=new)
            elif changed <= 3:
                print(row[0], who, "->", new[:230])
    if "--quiet" not in sys.argv or changed:                                              # the 10-minute job only speaks when it actually changed something
        print(time.strftime("%H:%M:%S"), ("changed" if "--apply" in sys.argv else "would change"), changed, "of", len(names), "photos with confirmed names", flush=True)
