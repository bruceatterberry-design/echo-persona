from core.schema import speakable as S


def test_compass_points_are_spoken_in_words():
    assert S("Winds NW at 10 mph.") == "Winds northwest at 10 mph."
    assert S("Wind SE 5 to 10 mph, gusts SW.") == "Wind southeast 5 to 10 mph, gusts southwest."
    assert S("Mostly clear with a NE wind.") == "Mostly clear with a northeast wind."
    assert S("Winds out of the SSW at 12.") == "Winds out of the south-southwest at 12."
    assert S("Wind from the W at 8 mph.") == "Wind from the west at 8 mph."
    assert S("N wind 5 mph.") == "north wind 5 mph."
    assert S("Heading to SE Asia next year.") == "Heading to southeast Asia next year."


def test_things_that_are_not_directions_are_left_alone():
    assert S("My cousin lives in Omaha, NE.") == "My cousin lives in Omaha, NE."
    assert S("Call E. Smith or S. Jones.") == "Call E. Smith or S. Jones."
    assert S("The NEW plan is fine, and the NSW team.") == "The NEW plan is fine, and the NSW team."
    assert S("I said E and she said W.") == "I said E and she said W."
    assert S("Hello 💐 there") == "Hello there"


def test_degree_sign_is_spoken_as_degrees():
    assert S("It's 44°F outside.") == "It's 44 degrees Fahrenheit outside."
    assert S("High 60°, low 41°.") == "High 60 degrees, low 41 degrees."
    assert S("Feels like 40° today.") == "Feels like 40 degrees today."
    assert S("Down to -5° tonight, maybe −3°C.") == "Down to minus 5 degrees tonight, maybe minus 3 degrees Celsius."
    assert S("About 72.5 ° F now") == "About 72.5 degrees Fahrenheit now"
    assert S("Winds NW at 5 mph, 44°.") == "Winds northwest at 5 mph, 44 degrees."
    assert S("A 90° turn, and 45 ° angle") == "A 90 degrees turn, and 45 degrees angle"
