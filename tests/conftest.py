import pytest


@pytest.fixture(autouse=True)
def no_real_voice_profiles(tmp_path, monkeypatch):
    """Tests never load the real voice profiles in data/speakers (tests that need profiles pass their own)."""
    import core.server
    from voice.speaker import SpeakerID
    monkeypatch.setattr(core.server, "SpeakerID",
                        lambda model, _dir, *a: SpeakerID(model, tmp_path / "no-speakers", *a))


@pytest.fixture(autouse=True)
def no_live_accumulator_data(tmp_path, monkeypatch):
    """Tests never read or write the live Echo Accumulator data (data/accumulator) or touch the dataset drive: both point into the test's own folder."""
    import core.accumulator
    monkeypatch.setattr(core.accumulator, "DATA", tmp_path / "accumulator")


@pytest.fixture(autouse=True)
def no_live_pinned_topics(tmp_path, monkeypatch):
    """Tests never read or write the live pinned topics (data/pinned_topics.json)."""
    import core.pinned
    monkeypatch.setattr(core.pinned, "PATH", tmp_path / "pinned_topics.json")


@pytest.fixture(autouse=True)
def no_real_chrome_or_youtube(monkeypatch):
    """Tests never open Chrome, look things up on YouTube or download audio (a test once opened a real video).
    Tests that check these pass their own fakes on top."""
    from core import browser, music
    monkeypatch.setattr(browser, "youtube_top", lambda q, r=False, *_: None)
    monkeypatch.setattr(browser, "youtube_tabs", lambda: None)   # never asks the real Chrome what's open
    import subprocess
    import types
    monkeypatch.setattr(browser, "subprocess", types.SimpleNamespace(   # only the browser's copy, not Python's own
        run=lambda *a, **k: None, Popen=lambda *a, **k: None, DEVNULL=subprocess.DEVNULL,
        SubprocessError=subprocess.SubprocessError))
    monkeypatch.setattr(music, "fetch_info", lambda vid: (_ for _ in ()).throw(RuntimeError("no YouTube in tests")))
    monkeypatch.setattr(music, "download_audio", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no YouTube in tests")))


@pytest.fixture(autouse=True)
def no_real_full_browser(monkeypatch):
    """Tests never start the invisible Chrome (core/jsbrowser.py); tests that check it fake it themselves."""
    from core import jsbrowser, web
    def blocked(url):
        raise web.FetchError("no full browser in tests")
    monkeypatch.setattr(jsbrowser, "render", blocked)


@pytest.fixture(autouse=True)
def fresh_scheduler(tmp_path, monkeypatch):
    """Each test gets its own conversation-first scheduler (core/sched.py is one per process): a conversation in one
    test must not keep another test's background work waiting. Memory is never "low" in tests; settings are defaults."""
    import core.sched as sched
    s = sched.Scheduler(settings=tmp_path / "no-scheduler.json", memory_probe=lambda: 50)
    monkeypatch.setattr(sched, "SCHED", s)
    for mod in ("core.server", "core.llm"):
        m = __import__(mod, fromlist=["x"])
        if hasattr(m, "SCHED"):
            monkeypatch.setattr(m, "SCHED", s)
    return s


@pytest.fixture(autouse=True)
def no_real_music_splitting(monkeypatch):
    """Tests never load Demucs (core/hearing.py part 2); tests that check splitting pass a fake Separator."""
    from core import hearing

    def blocked(self, y, sr=hearing.SR):
        raise RuntimeError("no Demucs in tests")
    monkeypatch.setattr(hearing.Separator, "split", blocked)
    monkeypatch.setattr(hearing.Separator, "_load", lambda self: (_ for _ in ()).throw(RuntimeError("no Demucs in tests")))


@pytest.fixture(autouse=True)
def no_real_daydream(tmp_path, monkeypatch):
    """Daydream (core/daydream.py) is off in tests unless a test switches it on with its own config."""
    from core import daydream
    monkeypatch.setattr(daydream, "CONFIG", tmp_path / "no-echo.yaml")
    monkeypatch.setattr(daydream, "BRIDGE", "http://127.0.0.1:9")   # never the real Dream Bridge / tower
    from core import daydream_train
    monkeypatch.setattr(daydream_train, "DATA", tmp_path / "daydream-data")
    monkeypatch.setattr(daydream_train, "LOG", tmp_path / "training-log.jsonl")
    monkeypatch.setattr(daydream_train, "restart_core", lambda *a, **k: None)   # never restart the live Echo


@pytest.fixture(autouse=True)
def no_real_dream_questions(tmp_path, monkeypatch):
    """Tests never read the real Dream Bridge question queue (data/dream-bridge/proposals.sqlite)."""
    from memory import dreamq
    monkeypatch.setattr(dreamq, "DB", tmp_path / "no-dream-bridge.sqlite")


@pytest.fixture(autouse=True)
def no_real_plugin_state(tmp_path_factory, monkeypatch):
    """Tests never touch the live NewTricks state (loaded plugins, their saved data and credentials). Found 2026-11-12: after some full test
    runs Echo's loaded plugin was gone. Every test gets its own empty plugin folder; tests that need more patch their own on top."""
    from core import plugins
    monkeypatch.setattr(plugins, "DIR", tmp_path_factory.mktemp("plugins"))
    monkeypatch.setattr(plugins, "CONFIG", tmp_path_factory.mktemp("ntcfg") / "newtricks.json")
    for reg in (plugins._triggers, plugins._rules, plugins._auto, plugins._fast, plugins._fast_state):
        monkeypatch.setattr(plugins, [k for k, v in vars(plugins).items() if v is reg][0], {})


@pytest.fixture(autouse=True)
def no_real_tower_bridge(monkeypatch):
    """Tests never call the real Dream Bridge on 127.0.0.1:47803 (a plugin with a Tower capability would). Tests that check the Tower pass their own fake."""
    from core import towerstatus
    monkeypatch.setattr(towerstatus, "_post", lambda payload, timeout: (_ for _ in ()).throw(ConnectionError("no bridge in tests")))
    for d, blank in ((towerstatus._cache, {"at": 0.0, "v": None}), (towerstatus._caps, {"at": -1e9, "list": []}), (towerstatus._models, {"at": -1e9, "ttl": 0.0, "v": None})):
        d.update(blank)
    monkeypatch.setattr(towerstatus, "_last", [])


@pytest.fixture(autouse=True)
def no_live_evolve_findings(monkeypatch):
    """Echo Evolve research (evolve/share.py) reads the LIVE evolve database; tests must never see it (it would add a question to a scripted conversation).
    The tests of share.py itself import their own copy with a temporary root."""
    try:
        import evolve.share
    except Exception:  # noqa: BLE001
        return
    monkeypatch.setattr(evolve.share, "questions", lambda: [])
