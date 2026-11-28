import time
from core import answers as a

SRC = [{"title": "Britannica", "url": "https://www.britannica.com/x"}]
ANS = "Mount Everest is about 29,032 feet tall, according to the latest survey."


def test_general_questions():
    assert a.is_general("Hey Echo, how tall is Mount Everest?")
    assert a.is_general("who wrote the novel Moby Dick")
    assert a.is_general("how many people live in Tokyo") and a.is_general("what's the capital of Ohio") and a.is_general("is a tomato a fruit or a vegetable")
    for no in ("what a lovely evening", "what a great idea that was", "how nice of you to ask", "why not", "what is my wife's name", "what did the loved one say today", "what's the weather tomorrow", "what is 5 plus 7",
               "what time is it now", "how are you feeling today", "play some music", "who is the owner"):
        assert not a.is_general(no), no


def test_save_find_and_fuzzy(tmp_path):
    b = a.Book(tmp_path / "a.sqlite")
    assert b.find("how tall is Mount Everest?") is None
    assert b.save("how tall is Mount Everest?", ANS, SRC, "owner")
    assert b.find("Hey Echo, how tall is mount everest")["answer"] == ANS
    assert b.find("how tall is Mount Fuji?") is None           # different thing: no match
    assert b.save("how tall is Mount Everest?", ANS + " Updated.", SRC) == b.save("how tall is mount everest", ANS, SRC)
    assert b.count() == 1


def test_not_kept_when_no_answer_or_no_sources(tmp_path):
    b = a.Book(tmp_path / "a.sqlite")
    assert b.save("how tall is Mount Everest?", "I couldn't find that, sorry about that.", SRC) is None
    assert b.save("how tall is Mount Everest?", ANS, []) is None


def test_expiry_volatile_vs_stable(tmp_path):
    b = a.Book(tmp_path / "a.sqlite")
    now = time.time()
    b.save("who won the game last night", "The Cardinals won that game by three runs last night.", SRC, now=now)
    b.save("how tall is Mount Everest", ANS, SRC, now=now)
    later = now + 7 * 3600
    assert b.find("who won the game last night", now=later) is None
    assert b.find("how tall is Mount Everest", now=later)


def test_loved_one_masked_and_forget(tmp_path):
    b = a.Book(tmp_path / "a.sqlite")
    i = b.save("what is dyslexia exactly", "Dyslexia is a learning difference affecting reading and spelling skills.", SRC, "loved_one")
    assert b.items()[0]["answer"] == "" and "the loved one" in b.items()[0]["question"]
    assert b.find("what is dyslexia exactly")      # still useful to everyone
    assert b.forget(i) and b.count() == 0


def test_prune(tmp_path):
    b = a.Book(tmp_path / "a.sqlite", {**a.DEFAULTS, "max_answers": 2})
    for q in ("capital of France city", "capital of Spain city", "capital of Italy city"):
        b.save(q, "The answer is a well known city in Europe, as pages say.", SRC)
    assert b.count() == 2


def test_material_requests():
    t = "Echo, can you make a data sheet for matching colors"
    assert a.is_material(t) and not a.is_general(t)
    q = a.material_query(t)
    assert "matching colors" in q and "moderate severe" in q
    roster = [{"name": "Sam Jones", "code": "Student A"}]
    assert a.material_query("create a data sheet for Sam Jones counting to ten", roster) is None
    assert not a.is_material("what is a data sheet")


def test_table_request_for_loved_one():
    assert a.is_material("Echo, create a table of colors for my class", "loved_one")
    assert a.is_material("create a table for tracking matching colors", "loved_one")
    assert not a.is_material("create a table for tracking my workouts", "owner")


def test_search_falls_back_to_bing(monkeypatch):
    from core import search, web
    def boom(q, n): raise web.FetchError("down")
    monkeypatch.setattr(search, "_ddg", boom)
    monkeypatch.setattr(search, "_bing", lambda q, n: [search.Hit("T", "https://example.org/x", "s")])
    monkeypatch.setattr(search, "_settings", lambda: {"providers": ["google", "duckduckgo", "bing"], "google_key": "", "google_cx": ""})
    assert search.search("anything at all here")[0].url == "https://example.org/x" and search.last_provider == "bing"


def test_bing_link_unwrapped():
    from core import search
    import base64
    u = base64.urlsafe_b64encode(b"https://www.example.com/page").decode().rstrip("=")
    assert search.unwrap_bing(f"https://www.bing.com/ck/a?!&amp;&amp;u=a1{u}&amp;ntb=1") == "https://www.example.com/page"


def test_search_history_is_per_person(tmp_path):
    b = a.Book(tmp_path / "a.sqlite")
    assert b.log_search("owner", "how tall is Mount Everest?") and b.log_search("loved_one", "matching colors data sheet")
    assert b.log_search("owner", "how tall is mount everest") and not b.log_search("unknown", "something to search")
    h = b.history("owner")
    assert len(h) == 1 and h[0]["n"] == 2 and b.history("loved_one")[0]["q"].startswith("matching")
    assert b.forget_history("owner") == 1 and b.history("owner") == []


def test_nasa_pictures(monkeypatch):
    from core import imagesearch as im
    assert im.nasa_subject("How far away is the planet Saturn from the sun?") == "saturn"       # the specific name beats the generic word "planet"
    assert im.nasa_subject("what is the capital of France") is None
    assert im.allowed_image("https://images-assets.nasa.gov/image/PIA01973/PIA01973~medium.jpg")
    assert not im.allowed_image("https://evil.example.com/x.jpg") and not im.allowed_image("http://images-assets.nasa.gov/x.jpg")
    class R:
        def raise_for_status(self): pass
        def json(self):
            return {"collection": {"items": [
                {"data": [{"title": "No text", "nasa_id": "A1", "description": ""}], "links": [{"href": "https://images-assets.nasa.gov/image/A1/A1~thumb.jpg"}]},
                {"data": [{"title": "Saturn", "nasa_id": "B2", "description": "<p>The <b>ringed</b> planet.</p>"}], "links": [{"href": "https://images-assets.nasa.gov/image/B2/B2~small.jpg"}]},
                {"data": [{"title": "Bad host", "nasa_id": "C3"}], "links": [{"href": "https://evil.example.com/C3.jpg"}]}]}}
    monkeypatch.setattr(im.httpx, "get", lambda *a, **k: R())
    got = im.nasa_lookup("saturn")
    assert [g["title"] for g in got] == ["Saturn", "No text"]                      # described first; the foreign host is dropped
    assert got[0]["image"].endswith("B2~small.jpg") and got[0]["snippet"] == "The ringed planet." and got[0]["url"].endswith("/details/B2")


def test_astronomy_events_are_about_the_sky_not_the_town():
    from core import tools
    t = "what kind of astronomy events are going on tonight"
    assert tools.is_astronomy(t) and not tools.is_events(t) and tools.is_sky_tonight(t)
    assert "skywatching" in tools.astronomy_query(t) and "NASA what's up" in tools.astronomy_query(t)
    call = tools.prefetch_calls(t)[0]["function"]["arguments"]
    assert call.get("prefer") == "nasa.gov" and "skywatching" in call["query"]                  # NASA's pages, not local events
    assert tools.is_events("what events are happening in town this weekend")                  # real local events still work
    assert tools.is_events("is there an astronomy club event at the local library tonight")   # plainly local wording stays local
    assert not tools.is_sky_tonight("how far is Saturn from the sun")
    from core import imagesearch as im
    assert im.nasa_subject(t) == "night sky" and im.nasa_subject("tell me about Saturn tonight") == "saturn"


def test_thin_answers_are_not_kept(tmp_path):
    b = a.Book(tmp_path / "a.sqlite")
    thin = "I found a NASA page with skywatching tips for November 2026, but it doesn't list the specific events happening tonight."
    assert b.save("what astronomy events are on tonight", thin, SRC) is None
    assert a.says_no_answer("The page does not mention anything about that, sorry.")
    assert not a.says_no_answer("Jupiter and Saturn are both visible in the evening sky this month.")


def test_sky_digest_sorts_dates_for_the_model():
    import datetime
    from core import tools
    page = ("Nov. 12: Northern Taurids peak; around five meteors per hour\nNov. 15-16: Mars and Jupiter appear 1.2 degrees apart before sunrise\n"
            "Nov. 17: Shine Bright for Voyager's Light-Day activation\nNov. 24: Full supermoon; first in a series of three\nSome other line")
    d = tools.sky_digest(page, datetime.date(2026, 11, 15))
    assert "Today is Sunday, November 15" in d
    assert "Happening today (tonight, or before sunrise): Nov. 15-16: Mars and Jupiter" in d
    assert "Within the next two days: Nov. 17" in d
    assert "Later (say the date, never \"tonight\"): Nov. 24: Full supermoon" in d
    assert "Taurids" not in d                                                      # already past: left out
    assert tools.sky_digest("nothing dated here", datetime.date(2026, 11, 15)) == ""


def test_sky_cards_and_picture_keywords():
    import datetime
    from core import tools, imagesearch as im
    page = ("• Around Nov. 12: Northern Taurids peak\n\n• Nov. 15-16: Mars and Jupiter appear 1.2 degrees apart before sunrise\n\n"
            "• Nov. 17-18: Leonids before dawn after moonset; up to around 15 meteors per hour\n\n• Nov. 24: Full supermoon; first in a series of three")
    ev = tools.sky_events(page, datetime.date(2026, 11, 15))
    assert [e["bucket"] for e in ev] == ["now", "soon", "later"] and ev[0]["when"] == "Nov. 15-16" and len(ev) == 3      # Taurids are past
    assert im.event_keywords("Mars and Jupiter appear 1.2 degrees apart before sunrise") == "Mars Jupiter"
    assert im.event_keywords("Leonids before dawn after moonset; up to around 15 meteors per hour") == "meteor shower"
    assert im.event_keywords("Full supermoon; first in a series of three") == "supermoon"
    assert im.event_keywords("Shine Bright for Voyager's Light-Day activation") == "Voyager"
    assert im.event_keywords("something unfamiliar") == "night sky"


def test_skywatcher_words_are_the_sky_not_the_town():
    from core import tools
    for t in ("what skywatcher events are happening tonight", "any stargazing tonight", "what is in the night sky tonight"):
        assert tools.is_sky_tonight(t) and not tools.is_events(t), t
    assert tools.is_events("what events are happening in town this weekend")
    assert "NEVER with local town events" in tools.SKY_HINT


def test_sky_chart_positions_are_sane():
    import datetime as dt
    from core import skychart as sc
    assert sc.phase_name(sc._positions(dt.datetime(2026, 11, 24, 12, tzinfo=dt.timezone.utc))["elong"])[0] == "Full Moon"     # NASA: full supermoon Nov 24
    assert sc.phase_name(sc._positions(dt.datetime(2026, 11, 9, 12, tzinfo=dt.timezone.utc))["elong"])[0] == "New Moon"
    alt, az = sc._positions(dt.datetime(2026, 6, 21, 17, 38, tzinfo=dt.timezone.utc))["pos"]["Sun"]      # summer solstice, local noon: high in the south
    assert 74 < alt < 78 and 150 < az < 170
    s = sc.sky_now(dt.datetime(2026, 11, 15, 20, 0, tzinfo=sc.TZ))
    assert s["state"] == "dark" and {o["name"] for o in s["objects"]} >= {"Moon", "Saturn", "Jupiter"} and "Riverside" in s["summary"]
    assert "never local town events" in sc.note_for_model(s)


def test_astronomy_events_vs_skywatcher():
    from core import tools
    ev = "what astronomy events are happening this week"
    assert tools.is_astro_events(ev) and not tools.is_skywatch(ev) and not tools.is_events(ev)
    calls = tools.prefetch_calls(ev)
    assert len(calls) == 2 and "launch" in calls[1]["function"]["arguments"]["query"].lower()      # sky events + launches/discoveries
    assert tools.is_astro_events("any rocket launches or supernova news happening tonight")
    for sw in ("what skywatcher events are happening tonight", "which planets are visible tonight", "any stargazing this morning"):
        assert tools.is_skywatch(sw) and not tools.is_astro_events(sw), sw
    assert len(tools.prefetch_calls("what skywatcher events are happening tonight")) == 1


def test_sky_chart_views():
    import datetime as dt
    from core import skychart as sc
    now = dt.datetime(2026, 11, 15, 18, 0, tzinfo=sc.TZ)
    dawn = sc.sky_now(now, "dawn")
    assert dawn["looking_at"] == "before sunrise" and "5:" in dawn["when"] and any(o["name"] == "Venus" and o["up"] for o in dawn["objects"])
    assert sc.sky_now(now, "evening")["looking_at"] == "8 PM tonight"


def test_number_sequence_puzzles_are_worked_out_not_searched():
    """Training session 2026-11-24: 'What comes next in this sequence: 2, 6, 12, 20, 30?' was sent to a web search and got a non-answer."""
    from core import answers as a
    for q in ("What comes next in this sequence: 2, 6, 12, 20, 30?", "What comes next in this sequence: 3, 8, 15, 24, 35?", "Which number comes next: 1, 1, 2, 3, 5?",
              "what is the next number in 4, 9, 16, 25"):
        assert not a.is_general(q), q
    assert a.is_general("how many people live in Tokyo") and a.is_general("who wrote the novel Moby Dick")


def test_house_and_followup_questions_are_not_web_searches():
    """2026-11-24 log review: these were searched on the web (Facebook posts, a TV show) instead of answered from the camera log / memory."""
    for no in ("Did anything happen at the carport?", "What's the name of the path that they're on?", "What models are on this Mac?",
               "Is the tower on right now?", "Who is that walking by the back door?", "Is anyone at the front door?", "What are those cats doing?"):
        assert not a.is_general(no), no
    assert a.is_general("how tall is Mount Everest") and a.is_general("who wrote the novel Moby Dick")
