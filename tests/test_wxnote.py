from core import wxnote
from echolink import panel


def test_compass_from_degrees():
    assert panel._compass(0) == "north" and panel._compass(225) == "southwest" and panel._compass(315) == "northwest"
    assert panel._compass(135) == "southeast" and panel._compass(359) == "north" and panel._compass(None) == ""


def test_note_has_the_facts_and_words_not_letters():
    w = {"place": "Riverside, KY", "now": {"temp": 44, "feels": 40, "sky": "Clear", "wind": 5, "wind_from": "northwest", "humidity": 89},
         "hours": [{"time": "3 PM", "temp": 48, "sky": "Cloudy", "rain": 10}],
         "days": [{"day": "Thu", "hi": 60, "lo": 41, "sky": "Rain", "rain": 70}]}
    n = wxnote.note(w)
    assert "44°F" in n and "northwest at 5 mph" in n and "Thu high 60° low 41°" in n and "don't search" in n
