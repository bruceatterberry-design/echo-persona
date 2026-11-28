"""Echo Evolve's own SQLite (data/evolve/evolve.sqlite). Separate from Echo's memory.sqlite: nothing here is a memory, and nothing in it
is trusted as a fact. Stage 1 creates the tables; later stages fill them."""
from __future__ import annotations

import json
import sqlite3
import time

from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY, t REAL NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL, source TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS proposals (id INTEGER PRIMARY KEY, created REAL NOT NULL, title TEXT NOT NULL, problem TEXT, solution TEXT, files TEXT, deps TEXT,
  benefits TEXT, risks TEXT, benchmark TEXT, rollback TEXT, risk_class TEXT NOT NULL DEFAULT 'production', status TEXT NOT NULL DEFAULT 'pending', decided REAL, decided_by TEXT);
CREATE TABLE IF NOT EXISTS queue (id INTEGER PRIMARY KEY, created REAL NOT NULL, question TEXT NOT NULL, origin TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 5,
  status TEXT NOT NULL DEFAULT 'queued', where_run TEXT NOT NULL DEFAULT 'local', updated REAL, result TEXT, trust TEXT NOT NULL DEFAULT 'speculative');
CREATE TABLE IF NOT EXISTS snapshots (id INTEGER PRIMARY KEY, created REAL NOT NULL, label TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT, git_ref TEXT);
CREATE TABLE IF NOT EXISTS verifications (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, item_id INTEGER NOT NULL, by TEXT NOT NULL, evidence TEXT NOT NULL, at REAL NOT NULL, UNIQUE(kind, item_id));
CREATE TABLE IF NOT EXISTS usage (day TEXT NOT NULL, provider TEXT NOT NULL, calls INTEGER NOT NULL DEFAULT 0, fails INTEGER NOT NULL DEFAULT 0, chars_out INTEGER NOT NULL DEFAULT 0, chars_in INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, provider));
CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, t REAL NOT NULL, provider TEXT NOT NULL, ok INTEGER NOT NULL, ms INTEGER, why TEXT);
CREATE TABLE IF NOT EXISTS discussions (id INTEGER PRIMARY KEY, created REAL NOT NULL, question TEXT NOT NULL, mode TEXT NOT NULL, by TEXT NOT NULL, status TEXT NOT NULL, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS candidates (id INTEGER PRIMARY KEY, created REAL NOT NULL, text TEXT NOT NULL, trust TEXT NOT NULL DEFAULT 'speculative', provenance TEXT NOT NULL, discussion_id INTEGER, status TEXT NOT NULL DEFAULT 'awaiting_owner', decided REAL);
CREATE TABLE IF NOT EXISTS tunable_changes (id INTEGER PRIMARY KEY, t REAL NOT NULL, name TEXT NOT NULL, old TEXT, new TEXT, reason TEXT, by TEXT NOT NULL, reverted REAL);
CREATE TABLE IF NOT EXISTS syncs (id INTEGER PRIMARY KEY, t REAL NOT NULL, tower TEXT, queued INTEGER, oldest_wait_s REAL);
CREATE TABLE IF NOT EXISTS dependencies (id INTEGER PRIMARY KEY, created REAL NOT NULL, name TEXT NOT NULL, version TEXT NOT NULL, sha256 TEXT NOT NULL, report TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending');
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""
STATUSES = {"pending", "approved", "rejected", "applied", "rolled_back", "expired"}


def conn() -> sqlite3.Connection:
    paths.ensure()
    c = sqlite3.connect(paths.DB, timeout=5)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    have = {r[1] for r in c.execute("PRAGMA table_info(queue)")}
    for col, ddl in (("job_id", "TEXT"), ("attempts", "INTEGER NOT NULL DEFAULT 0"), ("reason", "TEXT"), ("task", "TEXT NOT NULL DEFAULT 'hypothesize'"), ("submitted", "REAL"), ("shared", "REAL"), ("due", "REAL")):
        if col not in have:
            c.execute(f"ALTER TABLE queue ADD COLUMN {col} {ddl}")
    c.execute("INSERT OR IGNORE INTO meta VALUES ('schema', '1')")
    return c


def add_history(kind: str, summary: str, source: str = "evolve", detail: dict | None = None) -> int:
    with conn() as c:
        return c.execute("INSERT INTO history (t, kind, summary, source, detail) VALUES (?,?,?,?,?)",
                         (time.time(), kind[:40], summary[:300], source[:60], json.dumps(detail or {}))).lastrowid


def history(limit: int = 20) -> list[dict]:
    with conn() as c:
        return [{"t": r["t"], "kind": r["kind"], "summary": r["summary"], "source": r["source"]}
                for r in c.execute("SELECT * FROM history ORDER BY id DESC LIMIT ?", (limit,))]


def proposals(status: str | None = "pending", limit: int = 20) -> list[dict]:
    q, a = "SELECT * FROM proposals", []
    if status:
        q += " WHERE status=?"
        a.append(status)
    with conn() as c:
        return [dict(r) for r in c.execute(q + " ORDER BY id DESC LIMIT ?", (*a, limit))]


def counts() -> dict:
    with conn() as c:
        p = {r[0]: r[1] for r in c.execute("SELECT status, COUNT(*) FROM proposals GROUP BY status")}
        q = {r[0]: r[1] for r in c.execute("SELECT status, COUNT(*) FROM queue GROUP BY status")}
        h = c.execute("SELECT COUNT(*) FROM history").fetchone()[0]
        cand = c.execute("SELECT COUNT(*) FROM candidates WHERE status='awaiting_owner'").fetchone()[0]
    return {"proposals": p, "queue": q, "history": h, "candidates": cand}
