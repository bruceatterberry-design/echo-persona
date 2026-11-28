"""Echo's reading of the church's public website (core/church.py, scripts/church_sync.py) and the Church plugin's use of it. All text below is made up in the same shape as the real pages."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from core import church

ROOT = Path(__file__).resolve().parents[1]
BULLETIN = """Sunday Bulletin
Welcome
In Sympathy
The family of Pat Example
New Requests
Sam Sample, Terry Test, & Jo Jones
Ongoing Prayers
Ann & Bob Alpha, Cy Beta, Dee Gam-
ma, Ed Delta, & Flo Epsilon
Ken-Tenn Food Bank, Our Pastors & Church, Those in Recovery,
Our Community, Troops & First Responders, & Our Country
Please send removals or additions to
office@example.org
Loving | Growing | Serving
November 15 - 21
Sunday
8:30 a.m. - Prayer in the Sanctuary
9:30 a.m. - Coffee Fellowship
Monday
8:00 a.m. - Coffee Shop
Wednesday
11:15 a.m. - Ladies Lunch @ The Keg
5:30 p.m. - Youth
Friday
6:30 p.m. - Celebrate Recovery
example.org/calendar
Willingham Center
Monday - Friday
7:30 a.m. - 1:00 p.m.
"""
ENEWS = """<html><body><table><tr><td>ENews</td></tr><tr><td>November 13th 2026</td></tr><tr><td>Step Into This Story</td></tr><tr><td>Love</td></tr><tr><td>2 Corinthians 8:1-7</td></tr>
<tr><td><a href="https://www.example.org/s/111526-Sunday-Bulletin.pdf">Sunday Bulletin</a></td></tr><tr><td>Donuts &amp; Disciples</td></tr><tr><td>Ladies Lunch</td></tr>
<tr><td>Newsletter Deadline</td></tr><tr><td>November 25th</td></tr><tr><td>Please take a couple of minutes and complete this survey.</td></tr>
<tr><td><img width="600" src="https://mcusercontent.com/abc/images/one.png"></td></tr><tr><td><img width="600" src="https://gallery.mailchimp.com/x/y.png"></td></tr>
<tr><td><img width="24" src="https://cdn-images.mailchimp.com/icons/social-block-v2/outline-light-facebook-48.png"></td></tr><tr><td><img width="600" src="https://us16.admin.mcusercontent.com/z/two.jpg?x=1&amp;y=2"></td></tr>
<tr><td>Copyright 2026 Example Church</td></tr></table></body></html>"""


def test_bulletin_calendar_and_prayers():
    b = church.parse_bulletin(BULLETIN)
    assert b["week"]["label"] == "November 15 - 21" and [d["day"] for d in b["week"]["days"]] == ["Sunday", "Monday", "Wednesday", "Friday"]
    assert b["week"]["days"][2]["items"] == [{"time": "11:15am", "what": "Ladies Lunch @ The Keg"}, {"time": "5:30pm", "what": "Youth"}]
    assert not any("Willingham" in i["what"] for d in b["week"]["days"] for i in d["items"])                 # the office-hours block is not part of the week
    p = b["prayers"]
    assert p["sympathy"] == ["The family of Pat Example"] and p["new"] == ["Sam Sample", "Terry Test", "Jo Jones"]
    assert p["ongoing"] == ["Ann & Bob Alpha", "Cy Beta", "Dee Gamma", "Ed Delta", "Flo Epsilon"]              # hyphen break rejoined, trailing & removed
    assert p["general"] == ["Ken-Tenn Food Bank", "Our Pastors & Church", "Those in Recovery", "Our Community", "Troops & First Responders", "Our Country"]
    assert p["send_changes_to"] == "office@example.org"


def test_bulletin_without_either_part_and_garbage():
    assert church.parse_bulletin("nothing useful here") == {"week": None, "prayers": None}
    assert church.parse_bulletin("")["week"] is None


def test_ligatures_restored_from_dictionary_and_name_rule():
    words = ({"meeting", "additions"}, {"christine"})
    assert church.fix_ligatures("Mee�ng and addi�ons", words) == "Meeting and additions"
    assert church.fix_ligatures("Be�y Pe�y, Su�on, Chris�ne", words) == "Betty Petty, Sutton, Christine"
    assert church.fix_ligatures("no marks here", words) == "no marks here"
    assert "�" not in church.fix_ligatures("x������y", words)


def test_enews_topic_items_dates_and_bulletin_link():
    e = church.parse_enews(ENEWS)
    assert e["topic"] == ["Step Into This Story", "Love", "2 Corinthians 8:1-7"] and e["scripture"] == "2 Corinthians 8:1-7"
    assert e["items"] == ["Donuts & Disciples", "Ladies Lunch", "Newsletter Deadline", "November 25th"]                 # a heading is never glued to the one before it
    assert e["bulletin_url"].endswith("111526-Sunday-Bulletin.pdf") and e["notes"] == ["Please take a couple of minutes and complete this survey."]
    assert church.parse_enews("<html>nothing</html>")["items"] == []


def test_worship_and_feed():
    w = church.parse_worship('<p>"Ancestry” Sermon Series</p><p>First Light @ 8:45 a.m.</p><p>New Day @ 10:45 a.m.</p><a href="/s/111526-Sunday-Bulletin.pdf">Bulletin</a>')
    assert w["series"] == "Ancestry" and w["times"] == [{"name": "First Light", "time": "8:45am"}, {"name": "New Day", "time": "10:45am"}] and w["bulletin_url"].endswith("/s/111526-Sunday-Bulletin.pdf")
    f = church.parse_feed("<item><title><![CDATA[eNews - November 13th 2026]]></title><link>https://mailchi.mp/x/y</link><pubDate>Fri, 13 Nov 2026 13:00:00 +0000</pubDate></item><item><title>old</title></item>")
    assert f == {"title": "eNews - November 13th 2026", "url": "https://mailchi.mp/x/y", "date": "Fri, 13 Nov 2026 13:00:00 +0000"}
    assert church.parse_feed("<rss></rss>") is None


@pytest.fixture()
def sync(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import church_sync
    monkeypatch.setattr(church_sync, "OUT", tmp_path / "church")
    return church_sync


def fake_fetch(pages, calls=None):
    def f(url, kind="html"):
        if calls is not None:
            calls.append(url)
        if url not in pages:
            raise OSError("down")
        v = pages[url]
        return v if isinstance(v, bytes) else v.encode()
    return f


def test_sync_reads_everything_and_keeps_old_parts_when_one_fails(sync, tmp_path):
    feed = "<item><title>eNews - November 13th 2026</title><link>https://mailchi.mp/x/y</link><pubDate>d</pubDate></item>"
    pages = {church.SITE + "/worship": '<p>First Light @ 8:45 a.m.</p><a href="/s/111526-Sunday-Bulletin.pdf">B</a>', sync.FEED: feed, "https://mailchi.mp/x/y": ENEWS,
             church.SITE + "/s/111526-Sunday-Bulletin.pdf": b"%PDF fake", church.SITE + "/": '<a href="/s/Nov-2026-Newsletter.pdf">n</a>',
             "https://mcusercontent.com/abc/images/one.png": b"p1", "https://us16.admin.mcusercontent.com/z/two.jpg?x=1&y=2": b"p2"}
    d = sync.run(fake_fetch(pages), lambda p: BULLETIN, now=1_800_000_000, read_img=lambda b: FLYER_DONUTS)
    assert d["errors"] == [] and d["week"]["label"] == "November 15 - 21" and d["prayers"]["new"][0] == "Sam Sample" and d["enews"]["items"][0] == "Donuts & Disciples"
    assert d["newsletter"] == {"month": "Nov 2026", "url": church.SITE + "/s/Nov-2026-Newsletter.pdf"} and d["watch"]["youtube"].startswith("https://www.youtube.com/@")
    assert (tmp_path / "church" / "latest.json").stat().st_mode & 0o777 == 0o600
    pages.pop(church.SITE + "/s/111526-Sunday-Bulletin.pdf")                                     # the bulletin download fails next time
    d2 = sync.run(fake_fetch(pages), lambda p: BULLETIN, now=1_800_000_100, read_img=lambda b: FLYER_DONUTS)
    assert d2["errors"] == ["Sunday bulletin: OSError"] and d2["week"]["label"] == "November 15 - 21" and d2["prayers"]["new"]           # the last good copy is kept
    d3 = sync.run(fake_fetch({}), lambda p: BULLETIN, now=1_800_000_200, read_img=lambda b: FLYER_DONUTS)
    assert len(d3["errors"]) >= 3 and d3["prayers"]["new"] and d3["read_ts"] == 1_800_000_200


def test_sync_same_bulletin_is_not_read_again_and_unreadable_one_is_an_error(sync):
    pages = {church.SITE + "/worship": '<a href="/s/b-Sunday-Bulletin.pdf">B</a>', church.SITE + "/s/b-Sunday-Bulletin.pdf": b"%PDF"}
    reads = []
    d = sync.run(fake_fetch(pages), lambda p: (reads.append(1), BULLETIN)[1])
    sync.run(fake_fetch(pages), lambda p: (reads.append(1), BULLETIN)[1])
    assert len(reads) == 1 and d["week"]
    bad = sync.run(fake_fetch({church.SITE + "/worship": '<a href="/s/c-Sunday-Bulletin.pdf">B</a>', church.SITE + "/s/c-Sunday-Bulletin.pdf": b"%PDF2"}), lambda p: "no calendar, no prayers")
    assert "Sunday bulletin: ValueError" in bad["errors"]


def test_sync_refuses_addresses_outside_the_church_and_oversize(sync):
    for url in ("https://evil.example.com/x", "http://www.examplefirstumc.org/", "https://www.examplefirstumc.org.evil.com/"):
        with pytest.raises(ValueError):
            sync.http(url)


def test_snapshot_reading(tmp_path):
    assert church.snapshot(tmp_path)["ok"] is False
    (tmp_path / "data" / "church").mkdir(parents=True)
    (tmp_path / "data" / "church" / "latest.json").write_text(json.dumps({"read_ts": 1000, "read_at": "x", "week": None}))
    s = church.snapshot(tmp_path, now=1000 + 7200)
    assert s["ok"] and s["age_hours"] == 2.0
    (tmp_path / "data" / "church" / "latest.json").write_text("{bad")
    assert church.snapshot(tmp_path)["ok"] is False
    t = church.as_text({"ok": True, "read_at": "t", "prayers": {"new": ["A B"], "sympathy": [], "ongoing": [], "general": []}, "week": None})
    assert "A B" not in t                                                                        # prayer names only when asked for


def _plugin():
    spec = importlib.util.spec_from_file_location("church_plugin", Path.home() / "newtricks" / "plugins" / "church-companion" / "plugin.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.skipif(not (Path.home() / "newtricks" / "plugins" / "church-companion" / "plugin.py").exists(), reason="the NewTricks checkout isn't here")
def test_plugin_week_tool_and_fast_answers_without_leaking_prayers():
    m = _plugin()
    snap = {"ok": True, "read_at": "t", "age_hours": 1, "week": church.parse_bulletin(BULLETIN)["week"], "prayers": church.parse_bulletin(BULLETIN)["prayers"],
            "enews": {**church.parse_enews(ENEWS), "title": "eNews", "url": "https://x/y"}, "watch": {}}
    a = {"_church": snap}
    default = m.run("church_week", a)
    assert "Ladies Lunch" in default and "PRAYER LIST" not in default and "Sam Sample" not in default
    assert "Sam Sample" in m.run("church_week", {**a, "parts": "prayers"})
    assert "Sam Sample" in json.loads(m.run("fast", {**a, "text": "who is on the prayer list"}))["say"]
    assert "Sam Sample" not in json.loads(m.run("fast", {**a, "text": "what's happening at church this week"}))["say"]
    assert json.loads(m.run("fast", {"text": "who is on the prayer list"}))["say"] is None                  # nothing read yet: say nothing rather than guess
    d = m.church_week({"_church": {"ok": True, "week": {"label": "<script>", "days": [{"day": "Sunday", "items": [{"time": "9am", "what": "x" * 500}]}]}}})
    assert len(d["week"]["days"][0]["items"][0]["what"]) <= 90
    assert m.church_week({})["ok"] is False and "youtube.com/@examplechurch" in m.church_week({})["watch"]["youtube"]


FLYER_DONUTS = ["Donuts", "AND DISCIPLES", "EVERY SUNDAY IN NOVEMBER IN THE PARLOR", "Join us during Sunday School for donuts and table-talk conversations."]
FLYER_ART = ["STEP INTO THIS STORY", "Life la", "evertheless.", "tion: \"The", "the nan"]


def test_flyers_only_real_notices_with_a_date_day_or_time():
    f = church.flyer_from_lines(FLYER_DONUTS)
    assert f["title"] == "Donuts AND DISCIPLES" and f["details"][0].startswith("EVERY SUNDAY") and len(f["details"]) == 2
    g = church.flyer_from_lines(["Ladies Lunch", "THURSDAY, NOVEMBER 18", "Dutch treat lunch at The Keg in Riverside at 11:15 a.m."])
    assert g["title"] == "Ladies Lunch" and g["details"][0] == "THURSDAY, NOVEMBER 18"
    assert church.flyer_from_lines(FLYER_ART) is None                                                  # art and slogans are dropped
    assert church.flyer_from_lines(["Communication Survey", "Click Here"]) is None and church.flyer_from_lines(["Only one line Sunday"]) is None
    assert church.flyer_from_lines(["NEWSLETTER", "DEADLINE", "11/19/26", "Send articles to the office."])["title"].startswith("NEWSLETTER")


def test_enews_picture_addresses_only_the_newsletter_hosts_and_big_pictures():
    urls = church.enews_images(ENEWS)
    assert urls == ["https://mcusercontent.com/abc/images/one.png", "https://us16.admin.mcusercontent.com/z/two.jpg?x=1&y=2"]      # icon, small and other-host images skipped; &amp; fixed


def test_sync_reads_flyers_once_and_keeps_them(sync, tmp_path):
    feed = "<item><title>eNews</title><link>https://mailchi.mp/x/y</link><pubDate>d</pubDate></item>"
    pages = {church.SITE + "/worship": "<p>First Light @ 8:45 a.m.</p>", sync.FEED: feed, "https://mailchi.mp/x/y": ENEWS.replace("www.example.org", "www.examplefirstumc.org"), church.SITE + "/s/111526-Sunday-Bulletin.pdf": b"%PDF", church.SITE + "/": "<p>home</p>",
             "https://mcusercontent.com/abc/images/one.png": b"png1", "https://us16.admin.mcusercontent.com/z/two.jpg?x=1&y=2": b"png2"}
    reads = []
    def ocr(img):
        reads.append(img)
        return FLYER_DONUTS if img == b"png1" else FLYER_ART
    d = sync.run(fake_fetch(pages), lambda p: BULLETIN, now=1_800_000_000, read_img=ocr)
    assert [f["title"] for f in d["enews"]["flyers"]] == ["Donuts AND DISCIPLES"] and len(reads) == 2 and d["errors"] == []
    d2 = sync.run(fake_fetch(pages), lambda p: BULLETIN, now=1_800_000_100, read_img=ocr)
    assert len(reads) == 2 and d2["enews"]["flyers"] == d["enews"]["flyers"]                    # remembered: each picture is read once
    d3 = sync.run(fake_fetch(pages), lambda p: BULLETIN, now=1_800_000_200, read_img=lambda b: (_ for _ in ()).throw(OSError("reader down")))
    assert d3["enews"]["flyers"]                                                                  # cached ones survive a reader failure
    assert "Donuts AND DISCIPLES" in church.as_text({**d, "ok": True})


def test_sync_allows_the_picture_host_but_not_look_alikes(sync):
    sync.http  # noqa: B018
    for url in ("https://mcusercontent.com.evil.example/x.png", "https://evilmcusercontent.com/x.png"):
        with pytest.raises(ValueError):
            sync.http(url, "img")


def test_flyer_titles_join_short_heading_lines_but_not_dates():
    assert church.flyer_from_lines(["NO WEDNESDAY", "NIGHT ACTIVITIES", "November 25th", "HAPPY THANKSGIVING"])["title"] == "NO WEDNESDAY NIGHT ACTIVITIES"
    assert church.flyer_from_lines(["5TH SUNDAY", "BRUNCH", "NOVEMBER 29", "9:45"])["title"] == "5TH SUNDAY BRUNCH"
    assert church.flyer_from_lines(["Ladies Lunch", "THURSDAY, NOVEMBER 18", "at 11:15 a.m."])["title"] == "Ladies Lunch"
