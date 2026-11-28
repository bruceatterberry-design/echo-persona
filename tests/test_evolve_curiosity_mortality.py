"""Section 10 step 3 (option 1): curiosity-queue questions die at the dream-window close. Isolated EVOLVE_ROOT; the lineage log goes to its isolated state/ folder."""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import lineage as L  # noqa: E402


def chi(d, h, mi=0):
    return datetime(2026, 11, d, h, mi, tzinfo=L.TZ).timestamp()


@pytest.fixture()
def ev(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOLVE_ROOT", str(tmp_path))
    for m in [m for m in sys.modules if m == "evolve" or m.startswith("evolve.")]:
        del sys.modules[m]
    from evolve import audit, curiosity, paths, store
    return type("E", (), dict(c=curiosity, store=store, paths=paths, audit=audit, log=tmp_path / "state" / "lineage.jsonl"))


def add(ev, text, due, created=None, status="queued", priority=5, origin="owner"):
    with ev.store.conn() as c:
        return c.execute("INSERT INTO queue (created, question, origin, priority, status, where_run, updated, trust, task, due) VALUES (?,?,?,?,?, 'tower', 0, 'speculative', 'hypothesize', ?)",
                         (created or 1.0, text, origin, priority, status, due)).lastrowid


def st(ev, i):
    with ev.store.conn() as c:
        return c.execute("SELECT status FROM queue WHERE id=?", (i,)).fetchone()[0]


def test_enqueue_stamps_the_window_close(ev):
    r = ev.c.enqueue("Why did northern Ohio lakes freeze early this year?")
    with ev.store.conn() as c:
        row = c.execute("SELECT created, due FROM queue WHERE id=?", (r["id"],)).fetchone()
    assert row["due"] == L.window_close(row["created"]) and row["due"] > row["created"]


def test_past_due_queued_items_expire_rows_kept_and_logged(ev):
    a, b = add(ev, "old question about tides", chi(17, 22)), add(ev, "fresh question about moons", chi(18, 22))
    r = ev.c.expire_due(chi(17, 22, 1))
    assert r["expired"] == 1 and st(ev, a) == "expired" and st(ev, b) == "queued"
    lines = [json.loads(x) for x in ev.log.read_text().splitlines()]
    assert lines[0]["event"] == "expired" and lines[0]["count"] == 1 and "tides" not in json.dumps(lines)       # a count and origins, never the question text
    assert ev.c.next_item(chi(17, 22, 2))["id"] == b


def test_submitted_and_legacy_items_never_expire(ev):
    s, leg = add(ev, "in flight question here", chi(17, 22), status="submitted"), add(ev, "legacy question no due", None)
    assert ev.c.expire_due(chi(25, 12))["expired"] == 0 and st(ev, s) == "submitted" and st(ev, leg) == "queued"
    assert not ev.log.exists()


def test_nothing_logged_when_nothing_expires(ev):
    add(ev, "future question here", chi(18, 22))
    ev.c.expire_due(chi(17, 12))
    assert not ev.log.exists()


def test_urgency_lifts_the_closest_to_expiring_within_a_priority(ev):
    far = add(ev, "later question here", chi(19, 22), created=1.0)       # due tomorrow+: urgency 0
    near = add(ev, "soon question here", chi(17, 22), created=2.0)       # due tonight at 22:00
    assert ev.c.next_item(chi(17, 21, 30))["id"] == near               # same priority: the one about to expire goes first (older-first would pick `far`)
    assert ev.c.next_item(chi(17, 9))["id"] == far                      # far from the window: nothing else changes, oldest first


def test_priority_still_beats_urgency(ev):
    high = add(ev, "important question here", chi(19, 22), priority=7)
    add(ev, "urgent but minor question", chi(17, 22), priority=5)
    assert ev.c.next_item(chi(17, 21, 59))["id"] == high


def test_expiry_does_not_count_as_a_generation(ev):
    add(ev, "old question about tides", chi(17, 22), origin="discussion:4")
    ev.c.expire_due(chi(18, 1))
    assert L.generation(ev.log) == 1 and L.stats(ev.log)["generations"] == 0 and L.expired_events(5, ev.log)[0]["summary"].find("discussion") > 0


def test_lineage_failure_never_blocks_the_queue(ev, monkeypatch):
    add(ev, "old question about tides", chi(17, 22))
    monkeypatch.setattr(L, "log_expiry", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    assert ev.c.expire_due(chi(18, 1))["expired"] == 1


def test_urgency_adds_less_than_one_priority_step(ev):
    low_urgent = add(ev, "urgent but minor question", chi(17, 22), priority=5)
    high = add(ev, "priority six question here", chi(19, 22), priority=6)
    assert ev.c.next_item(chi(17, 21, 0))["id"] == high            # 5 + 0.75 < 6
    assert low_urgent != high


def test_next_item_itself_drops_expired_items(ev):
    a = add(ev, "old question about tides", chi(17, 22))
    assert ev.c.next_item(chi(18, 1)) is None and st(ev, a) == "expired" and L.expired_events(5, ev.log)[0]["count"] == 1
