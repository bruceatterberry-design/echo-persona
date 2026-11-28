import sqlite3
from echolink import voicestats as V


def test_frequent_keeps_only_repeated_short_clean_lines():
    replies = ["(smiles) Here it is. Is that you, the owner?"] * 3 + ["Here it is."] * 2 + [
        "Rare line said once only.", "It is 5 pm now.", "It is 5 pm now.", "It is 5 pm now.",
        "See https://x.com now.", "See https://x.com now.", "See https://x.com now.", "E.", "E.", "E.",
        "One two three four five six seven eight nine ten eleven twelve thirteen."] * 3
    got = V.frequent(replies)
    assert got[0] == "Here it is." and "Is that you, the owner?" in got
    assert "Rare line said once only." in got            # said 3 times above, so listed
    assert not any("pm" in s or "http" in s for s in got) and "E." not in got and not any("thirteen" in s for s in got)
    assert V.frequent(["Said twice only."] * 2) == []


def test_survey_reads_db_read_only(tmp_path):
    db = tmp_path / "m.sqlite"
    c = sqlite3.connect(db)
    c.execute("create table turns (id integer primary key, ts real, role text, content text)")
    for i in range(4):
        c.execute("insert into turns (ts, role, content) values (?, 'assistant', 'Sure thing, the owner.')", (1000 + i,))
    c.execute("insert into turns (ts, role, content) values (1, 'assistant', 'Sure thing, the owner.')")   # too old
    c.commit(); c.close()
    assert V.survey(db, now=2000) == ["Sure thing, the owner."]
    assert V.survey(tmp_path / "missing.sqlite") == []
