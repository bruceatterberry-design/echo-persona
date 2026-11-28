"""core/digestview.py: the read-only snapshot handed to the Morning Digest plugin. It must never raise (a plugin
asking for it must always get an answer, weather/night-report trouble and all) and must call the SAME code Echo's
own replies and nightly text already use, not a second copy."""
from unittest.mock import patch

from core import digestview


def test_snapshot_shape_on_success():
    fake_weather = {"place": "Riverside, KY", "now": {"temp": 42, "feels": 38, "sky": "Clear", "emoji": "☀️"},
                     "days": [{"day": "Today", "hi": 55, "lo": 30, "sky": "Sunny", "rain": 0}]}
    with patch("core.noaa.get", return_value=fake_weather), \
         patch("echolink.morning.gather", return_value={"people": 0, "pests": [], "vehicles": 2}), \
         patch("echolink.morning.text", return_value="Quiet night: 2 vehicles, nothing else."):
        snap = digestview.snapshot(now=1000.0)
    assert snap["at"] == 1000.0
    assert snap["weather"]["place"] == "Riverside, KY" and snap["weather"]["now"]["temp"] == 42
    assert snap["weather"]["today"]["hi"] == 55
    assert snap["night"]["summary"] == "Quiet night: 2 vehicles, nothing else."


def test_snapshot_never_raises_when_weather_fails():
    with patch("core.noaa.get", side_effect=RuntimeError("no NOAA station report")), \
         patch("echolink.morning.gather", return_value={}), \
         patch("echolink.morning.text", return_value="nothing to report"):
        snap = digestview.snapshot()
    assert snap["weather"] == {"error": "RuntimeError"}
    assert snap["night"]["summary"] == "nothing to report"


def test_snapshot_never_raises_when_night_report_fails():
    with patch("core.noaa.get", return_value={"place": "Riverside, KY", "now": {}, "days": []}), \
         patch("echolink.morning.gather", side_effect=OSError("no data")):
        snap = digestview.snapshot()
    assert snap["weather"]["place"] == "Riverside, KY"
    assert snap["night"] == {"error": "OSError"}
