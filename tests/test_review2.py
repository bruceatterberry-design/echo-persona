"""11-17, second outside review batch: memory correctness (items 1 and 4), privacy propagation, bridge boundaries, recovery, ingestion, small bugs."""
import pytest

from memory.store import CLEAR, Memory, MemoryStore, same_claim

LONG = "On the morning of {d} the whole family drove to the lake house together and spent the entire day fishing and grilling dinner by the water"


def mk(tmp_path):
    return MemoryStore(tmp_path / "m.sqlite")


# ---------------- item 1: merging ----------------
def test_a_changed_date_is_a_correction_not_a_repeat(tmp_path):
    s = mk(tmp_path)
    a, dup_a = s.add(Memory(content=LONG.format(d="June 3"), kind="memory"))
    b, dup_b = s.add(Memory(content=LONG.format(d="June 4"), kind="memory"))
    assert not dup_a and not dup_b and a.id != b.id                           # both kept: the new date is not swallowed


def test_a_negation_makes_it_a_different_claim(tmp_path):
    s = mk(tmp_path)
    a, _ = s.add(Memory(content="the owner says the tower is ready for the overnight dream run and everything on it passed the checks", kind="memory"))
    b, dup = s.add(Memory(content="the owner says the tower is not ready for the overnight dream run and everything on it passed the checks", kind="memory"))
    assert not dup and a.id != b.id


def test_learned_material_does_not_merge_with_personal_memories(tmp_path):
    s = mk(tmp_path)
    text = "The old mill by the river was built in the early nineteenth century and later turned into a small museum"
    a, _ = s.add(Memory(content=text, kind="memory", source="owner:chat"))
    b, dup = s.add(Memory(content=text, kind="knowledge", source="doc:history.pdf"))
    assert not dup and a.id != b.id                                            # independent provenance survives
    c, dup2 = s.add(Memory(content=text, kind="memory", source="owner:chat"))
    assert dup2 and c.id == a.id                                               # a true repeat still merges


def test_same_claim_rules():
    assert same_claim("we left at 5", "we left at 5 sharp") is True
    assert not same_claim("we left at 5", "we left at 6") and not same_claim("we went", "we never went") and not same_claim("in March", "in April")


def test_repeated_summary_keeps_the_link_to_every_span(tmp_path):
    s = mk(tmp_path)
    note = "They talked about the garden fence repair and planned to paint it on the weekend with the new grey paint"
    s.save(Memory(content=note, kind="summary", status="inferred", source="auto:conversation-summary", span="turns:10-20"))
    s.save(Memory(content=note, kind="summary", status="inferred", source="auto:conversation-summary", span="turns:21-30"))
    rows = s.db.execute("SELECT span FROM memories WHERE kind='summary'").fetchall()
    assert len(rows) == 1 and rows[0][0] == "turns:10-30"


# ---------------- item 4: updates ----------------
def test_update_writes_span_and_can_clear_optional_fields(tmp_path):
    s = mk(tmp_path)
    m, _ = s.add(Memory(content="Grandpa had a red barn", kind="memory", place="the farm", year=1962, span="turns:1-2"))
    u = s.update(m.id, span="turns:5-9")
    assert u.span == "turns:5-9" and s.get(m.id).span == "turns:5-9"           # the column is written (it was not)
    u = s.update(m.id, place=CLEAR, year=CLEAR)
    assert u.place is None and u.year is None and s.get(m.id).place is None   # None can finally be cleared
    assert s.update(m.id, place=None).place is None                            # None still means "not given"


def test_editing_a_memory_retires_its_facts_at_once(tmp_path):
    s = mk(tmp_path)
    m, _ = s.add(Memory(content="Pixel is a gray cat", kind="memory"))
    s.db.execute("INSERT INTO entities(type,name,mentions,created,by) VALUES ('pet','Pixel',1,0,'t')"); eid = s.db.execute("SELECT id FROM entities").fetchone()[0]
    s.db.execute("INSERT INTO facts(subject_id,predicate,value,status,confidence,source,memory_id,created) VALUES (?,?,?,?,?,?,?,0)", (eid, "color", "gray", "confirmed", 1.0, f"memory:{m.id}", m.id))
    s.db.execute("INSERT INTO extracted(memory_id,updated,at,model,facts) VALUES (?,?,?,?,1)", (m.id, 0, 0, "x")); s.db.commit()
    s.update(m.id, content="Pixel is an orange cat")
    assert s.db.execute("SELECT retired FROM facts WHERE memory_id=?", (m.id,)).fetchone()[0] is not None     # the old fact is no longer live
    assert s.db.execute("SELECT count(*) FROM extracted WHERE memory_id=?", (m.id,)).fetchone()[0] == 0       # and it will be read again


# ---------------- item 9: one connection, many threads ----------------
def test_one_threads_rollback_cannot_undo_or_commit_another_threads_work(tmp_path):
    import threading, time
    s = mk(tmp_path)
    s.db.execute("CREATE TABLE IF NOT EXISTS t(x TEXT)"); s.db.commit()
    started = threading.Event()

    def failing():
        try:
            with s.db:
                s.db.execute("INSERT INTO t VALUES ('A-half-done')")
                started.set(); time.sleep(0.4)
                raise RuntimeError("this transaction fails and rolls back")
        except RuntimeError:
            pass

    def other():
        started.wait()
        with s.db:                                           # used to join A's open transaction and be rolled back (or to commit A's half work)
            s.db.execute("INSERT INTO t VALUES ('B-complete')")

    a, b = threading.Thread(target=failing), threading.Thread(target=other)
    a.start(); b.start(); a.join(); b.join()
    got = sorted(r[0] for r in s.db.execute("SELECT x FROM t"))
    assert got == ["B-complete"]                             # A's work is gone, B's work is kept


# ---------------- item 2: forgetting must leave the prompt at once ----------------
def test_forgotten_memory_leaves_the_cached_pack_and_the_replayed_prompt(tmp_path):
    from memory.context import Pack
    from memory.entities import Entities
    from memory.retrieve import Retriever
    s = mk(tmp_path)
    ents = Entities(s, {"self": "the owner", "echo": "Echo", "entities": []})
    secret, _ = s.add(Memory(content="The secret surprise party for the neighbour is planned for Saturday evening", kind="memory", status="confirmed"))
    s.add(Memory(content="The garden needs watering on warm days", kind="memory", status="confirmed"))
    pack = Pack(s, ents, Retriever(s, ents))
    text, ids = pack.get(refresh=False)
    assert "surprise party" in text and secret.id in ids
    # the model saw the memory in a note stored with an earlier user turn
    s.add_turn("user", "what is planned?", "owner", sent="what is planned?\n\n[Memory notes: The secret surprise party for the neighbour is planned for Saturday evening]")
    s.add_turn("assistant", "Something nice.", None)
    s.get_meta("window_plain_until", "0")
    assert "surprise party" in s.turns_window(as_sent=True)[0]["content"]
    s.forget(secret.id)
    text2, ids2 = pack.get(refresh=False)                       # refresh=False: this used to keep serving the old text
    assert "surprise party" not in text2 and secret.id not in ids2
    assert "surprise party" not in s.turns_window(as_sent=True)[0]["content"]     # the stored note is no longer replayed
    # a corrected memory also leaves
    keep = next(m for m in s.all() if "garden" in m.content)
    pack.get(refresh=True); s.update(keep.id, content="The garden is watered on Tuesdays")
    t3, _ = pack.get(refresh=False)
    assert "Tuesdays" in t3 and "warm days" not in t3


# ---------------- item 11: recovery must prove the outcome ----------------
def test_restore_replays_todays_turns_from_the_journal(tmp_path):
    from memory import backup
    s = mk(tmp_path)
    s.add_turn("user", "before the snapshot", "owner"); s.add_turn("assistant", "ok", None)
    folder = tmp_path / "bk"; folder.mkdir()
    snap = backup.snapshot(s, folder)
    s.add_turn("user", "after the snapshot, today", "owner"); s.add_turn("assistant", "noted", None)       # in no snapshot and no day archive
    target = tmp_path / "restored.sqlite"
    r = backup.restore(backup.snapshots(folder)[0], target, None, journal=backup.journal_dir(s.path))
    import sqlite3
    got = [x[0] for x in sqlite3.connect(target).execute("SELECT content FROM turns ORDER BY id")]
    assert got == ["before the snapshot", "ok", "after the snapshot, today", "noted"] and r["replayed_turns"] == 2


def test_a_damaged_day_archive_refuses_the_restore_and_leaves_the_target_alone(tmp_path):
    import lzma
    from memory import backup, archive
    s = mk(tmp_path); s.add_turn("user", "hello", "owner")
    folder = tmp_path / "bk"; folder.mkdir(); backup.snapshot(s, folder)
    root = tmp_path / "ds"; day = root / archive.CONV_DIR / "2024"; day.mkdir(parents=True)
    f = day / "2024-01-02.jsonl.xz"; f.write_bytes(lzma.compress(b'{"id": 99, "role": "user", "content": "x", "ts": 1}\n'))
    f.with_name(f.name + ".sha256").write_text("0" * 64 + "  2024-01-02.jsonl.xz\n")               # the checksum does not match
    target = tmp_path / "live.sqlite"; target.write_bytes(b"the current database, untouched")
    import pytest
    with pytest.raises(ValueError, match="archive problem"):
        backup.restore(backup.snapshots(folder)[0], target, root)
    assert target.read_bytes() == b"the current database, untouched" and not (tmp_path / "live.sqlite.restoring").exists()


def test_drill_is_not_ok_when_turns_are_missing(tmp_path):
    from memory import backup
    s = mk(tmp_path)
    old = time_yesterday = __import__("time").time() - 3 * 86400
    for i in range(5):
        s.db.execute("INSERT INTO turns(role,content,ts) VALUES ('user',?,?)", (f"old {i}", old)); s.db.commit()
    folder = tmp_path / "bk"; folder.mkdir(); backup.snapshot(s, folder)
    for i in range(3):                                                  # turns from before today that are in neither the snapshot nor any archive nor the journal
        s.db.execute("INSERT INTO turns(role,content,ts) VALUES ('user',?,?)", (f"lost {i}", old)); s.db.commit()
    rep = backup.drill(s, folder, None)
    assert rep["integrity"] == "ok" and rep["turns_complete"] is False and rep["ok"] is False


def test_a_changed_original_keeps_its_first_checksum_so_verify_catches_it(tmp_path):
    from memory import archive
    s = mk(tmp_path); root = tmp_path / "ds"; (root / "raw" / "phone").mkdir(parents=True)
    f = root / "raw" / "phone" / "take.txt"; f.write_text("the original recording")
    archive.catalogue(s, root)
    first = s.db.execute("SELECT sha256 FROM sources").fetchone()[0]
    f.write_text("a quietly altered recording!!"); import os; os.utime(f, (1, 2))
    r = archive.catalogue(s, root)                                       # running this first used to adopt the altered file as the new baseline
    assert r["changed"] == 1 and r["changed_paths"] == ["raw/phone/take.txt"]
    assert s.db.execute("SELECT sha256 FROM sources").fetchone()[0] == first
    assert archive.verify(s, root)["mismatched"] == ["raw/phone/take.txt"]
