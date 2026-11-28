"""Read-only access to Echo's memory database. Echo Evolve never opens memory.sqlite for writing: `mode=ro` plus `PRAGMA query_only`, so
a bug here cannot change a memory. Changes to memory go through Echo's own store and, later, the approval flow."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from . import paths


def default_path() -> Path:
    return paths.ROOT / "data" / "memory.sqlite"


def open_ro(path: Path | str | None = None) -> sqlite3.Connection:
    p = Path(path) if path else default_path()
    c = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=3)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    return c
