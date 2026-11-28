import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import watch_watchdog as W  # noqa: E402

NOW = 1_800_000_000.0


def test_heartbeat_service_restarted_only_when_running_and_frozen():
    hb = lambda age: {"ts": NOW - age}  # noqa: E731
    assert W.decide(hb(10), 3600, NOW, 0) == (False, "alive")
    assert W.decide(hb(400), 3600, NOW, 0)[0] is True and "400 s old" in W.decide(hb(400), 3600, NOW, 0)[1]
    assert W.decide(hb(400), None, NOW, 0)[0] is False                                   # not running: launchd's job
    assert W.decide(hb(400), 60, NOW, 0) == (False, "just started")
    assert W.decide(hb(400), 3600, NOW, NOW - 100) == (False, "restarted recently")      # no restart loops
    assert W.decide(None, 3600, NOW, 0)[0] is True and W.decide(None, 100, NOW, 0)[0] is False
    assert W.decide({"bad": 1}, 3600, NOW, 0)[0] is True
    assert W.decide(hb(40), 3600, NOW, 0, stale_s=20)[0] is True                         # the --stale test switch
    assert W.decide(hb(500), 3600, NOW, 0, 600)[0] is False and W.decide(hb(700), 3600, NOW, 0, 600)[0] is True      # per-service limits (identity is slower)


def test_probe_service_needs_three_failures_in_a_row():
    d = W.decide_probe
    assert d(True, 2, 3600, NOW, 0) == (False, "alive", 0)                                # a pass resets the count
    assert d(False, 0, 3600, NOW, 0) == (False, "no answer (1/3)", 1)
    assert d(False, 1, 3600, NOW, 0) == (False, "no answer (2/3)", 2)
    go, why, n = d(False, 2, 3600, NOW, 0)
    assert go and "3 checks in a row" in why and n == 0
    assert d(False, 2, 3600, NOW, NOW - 100)[0] is False                                  # cooldown: no restart loop
    assert d(False, 5, 60, NOW, 0) == (False, "just started", 0)                         # core takes a minute to warm up: not a failure
    assert d(False, 5, None, NOW, 0) == (False, "not running (launchd restarts it)", 0)


def test_every_service_is_configured_sensibly():
    assert set(W.SERVICES) == {"watch", "watch-back", "watch-patio", "sweep", "sweep-patio", "identity", "core", "echolink"}
    for name, c in W.SERVICES.items():
        assert c["label"] == f"com.echopersona.{name}" and ("hb" in c) != ("probe" in c) and c["grace"] >= 150 and c["cooldown"] >= 600
        assert c.get("stale", 300) >= 300 and c.get("fails", 3) >= 3                     # nothing is restarted on a single hiccup
    assert W.SERVICES["echolink"]["probe"].startswith("https://127.0.0.1:") and W.SERVICES["core"]["probe"].endswith("/health")


def test_age_of_parses_ps_time(monkeypatch):
    import subprocess

    def fake(out):
        return lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=out)
    for out, want in (("05:05", 305), ("01:02:03", 3723), ("2-03:00:00", 2 * 86400 + 10800), ("", None)):
        monkeypatch.setattr(subprocess, "run", fake(out))
        assert W.age_of(1) == want
