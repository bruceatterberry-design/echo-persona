import pytest
from core import server as S

PUZZLES = ["If it rains, the picnic is cancelled. The picnic was not cancelled. Did it rain?",
           "The road is wet this morning but it did not rain. Name one likely cause.",
           "Did you watch the game?", "Why does snow melt faster on asphalt?"]
REAL = ["What's the weather like?", "Is there a tornado watch?", "Any storms coming tonight?", "Is it going to rain tomorrow?", "Should I bring an umbrella, is it raining out there?",
        "How cold is it outside?", "Will it snow this weekend?", "Any severe weather alerts?", "Is there a flood warning today?"]


@pytest.mark.parametrize("t", PUZZLES)
def test_puzzles_and_chat_do_not_get_weather_warnings(t):
    assert not S.weather_wanted(t)


@pytest.mark.parametrize("t", REAL)
def test_real_weather_questions_still_get_warnings(t):
    assert S.weather_wanted(t)


def test_environment_overrides_the_config_switch_both_ways(monkeypatch):
    monkeypatch.setenv("ECHO_WEATHER_GATE", "0")
    assert S.evolution_value("weather_gate", 0) == 0
    monkeypatch.setenv("ECHO_WEATHER_GATE", "1")
    assert S.evolution_value("weather_gate", 0) == 1
    monkeypatch.delenv("ECHO_WEATHER_GATE")
    assert S.evolution_value("no_such_switch_xyz", 0) == 0          # a missing key falls back to off
