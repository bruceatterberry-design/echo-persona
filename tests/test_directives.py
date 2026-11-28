from core import directives as d


def test_short_unchanged():
    assert d.prepare("hello Echo") == "hello Echo"


def test_long_saved_whole(tmp_path, monkeypatch):
    big = "ECHO: PREPARE FOR EVOLUTION\n" + "x" * 9000 + "\nTHE END"
    p = d.save(big, root=tmp_path)
    assert p.read_text() == big and p.parent == tmp_path / "docs" / "directives"
    n = d.note(big, p)
    assert p.name in n and "I do not say I am starting" in n and len(n) < 1200


def test_prepare_long_returns_note(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "ROOT", tmp_path)
    monkeypatch.setattr(d, "save", lambda t, root=tmp_path, now=None: d.save.__wrapped__(t, root) if False else (tmp_path / "x.md"))
    out = d.prepare("a" * 5000)
    assert out.startswith("[the owner pasted a long directive (5000 characters)")
