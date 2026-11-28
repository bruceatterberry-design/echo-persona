from core import chatdoc as c


def test_wants():
    assert c.wants("Echo, create a data sheet for matching colors", "loved_one") == "sheet"
    assert c.wants("make a spreadsheet to track attendance", "loved_one") == "sheet"
    assert c.wants("please write a document about circle time routines", "loved_one") == "doc"
    assert c.wants("create a worksheet on counting to ten", "loved_one") == "doc"
    assert c.wants("create a conference summary for the family meeting", "loved_one") == "doc"      # summary -> Google Docs
    assert c.wants("make a conference summary that includes a table of goals", "loved_one") == "doc"
    assert c.wants("create a data table for tracking prompts", "loved_one") == "sheet"              # data table -> Google Sheets
    assert c.wants("create a table of colors", "loved_one") == "sheet"
    assert c.wants("create a data sheet for matching colors", "owner") is None       # the loved one's feature
    assert c.wants("what is a data sheet", "loved_one") is None
    assert c.wants("make a playlist of calm songs", "loved_one") is None
    assert c.wants("create a reminder for the meeting", "loved_one") is None


def test_sanitize_removes_everything_active():
    dirty = ('```html\n<h1 onclick="x()">Colors</h1><script>alert(1)</script><p style="x">Hi <a href="http://evil">link</a>'
             '<img src="http://evil/x.png"></p><iframe src="http://evil"></iframe><table><tr><td>a</td></tr></table>\n```')
    out = c.sanitize_html(dirty)
    for bad in ("script", "alert", "onclick", "href", "<img", "iframe", "evil", "```"):
        assert bad not in out, bad
    assert "<h1>Colors</h1>" in out and "<td>a</td>" in out and "link" in out


def test_csv_and_title():
    rows = c.parse_csv("```csv\nDate,Trial,Prompt level,Notes\n11/16,1,,\n11/16,2,,\n```")
    assert rows[0][0] == "Date" and len(rows) == 3
    assert "<th>Date</th>" in c.table_html(rows) and "&nbsp;" in c.table_html(rows)
    assert c.title_of("doc", "x", "<h1>Circle Time</h1><p>..</p>") == "Circle Time"
    assert c.title_of("sheet", "Echo, create a data sheet for matching colors", "").lower().startswith("data sheet for matching")


def test_drafts_and_account_confirmation(tmp_path):
    d = c.Drafts(tmp_path)
    built = {"title": "T", "kind": "doc", "html": "<p>x</p>", "content": "<p>x</p>"}
    n = d.new("loved_one", "doc", "make a doc", "notes", built)
    assert d.pending("loved_one")["id"] == n["id"] and d.pending("owner") is None
    assert not d.confirmed("loved_one", "loved_one@x.com")
    d.confirm("loved_one", "the loved one@X.com")
    assert d.confirmed("loved_one", "loved_one@x.com") and not d.confirmed("loved_one", "other@x.com")
    n["state"] = "discarded"
    d.save(n)
    assert d.pending("loved_one") is None


def test_upload_goes_to_ai_documents(tmp_path):
    seen = {}
    class FakeDrive:
        def upload(self, account, name, content, kind):
            seen.update(account=account, name=name, kind=kind, content=content)
            return {"id": "1", "webViewLink": "https://docs.google.com/x"}
    d = {"title": "Colors", "kind": "sheet", "content": "a,b\n1,2\n", "created": 1794700000}
    f = c.upload(FakeDrive(), "loved_one@x.com", d)
    assert f["id"] == "1" and seen["kind"] == "sheet" and seen["account"] == "loved_one@x.com" and seen["name"].startswith("Colors (")


CSV = "Date,Trial,Prompt level,Notes\n11/16,1,,\n11/16,2,,\n11/16,3,,\n11/16,4,,\n"
HTML = "<h1>Circle Time</h1><p>" + "Children sit together and sing the hello song, then look at the calendar. " * 4 + "</p>"


class FakeHelper:
    def __init__(self, answer, ok=True):
        self.answer, self.ok, self.prompts = answer, ok, []

    def allowed(self, job):
        return self.ok and job == "documents"

    def ask(self, job, prompt, schema=None, timeout=None):
        self.prompts.append(prompt)
        return self.answer


def _local(monkeypatch, answers):
    import core.llm as llm
    calls = []

    class R:
        def __init__(self, t): self.t = t
        def raise_for_status(self): pass
        def json(self): return {"message": {"content": self.t}}

    def fake(host, body, timeout):
        calls.append(body)
        return R(answers[min(len(calls) - 1, len(answers) - 1)])
    monkeypatch.setattr(llm, "chat_post", fake)
    return calls


def test_build_prefers_the_stronger_helper_and_scrubs_names(monkeypatch):
    calls = _local(monkeypatch, ["unused"])
    h = FakeHelper(CSV)
    roster = [{"name": "Sam Jones", "code": "Student A"}]
    b = c.build("sheet", "make a data sheet for Sam Jones matching colors", "", "h", "m", helper=h, roster=roster)
    assert b["by"] == "claude" and not calls
    assert "Sam" not in h.prompts[0] and "Student A" in h.prompts[0]                  # real names never leave the Mac


def test_build_falls_back_to_local_and_retries_once(monkeypatch):
    calls = _local(monkeypatch, ["too short", CSV])
    b = c.build("sheet", "data sheet for colors", "", "h", "m", helper=FakeHelper(None))
    assert b["by"] == "local" and len(calls) == 2 and "could not be used" in calls[1]["messages"][1]["content"]
    _local(monkeypatch, ["nope", "still nope"])
    import pytest
    with pytest.raises(ValueError):
        c.build("doc", "document about circle time", "", "h", "m")


def test_doc_build_ok(monkeypatch):
    _local(monkeypatch, [HTML])
    b = c.build("doc", "document about circle time", "", "h", "m")
    assert b["title"] == "Circle Time" and "<p>" in b["html"]
