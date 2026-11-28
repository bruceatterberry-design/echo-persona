"""Detail check (core/metacog.py detail_note): deterministic, no model."""
from core import metacog

PUMP = ["The well pump was installed in 2008 and was replaced with a new one in August 2023."]


def test_asks_brand_but_notes_have_no_brand():
    assert "brand or make" in metacog.detail_note("What brand is the well pump?", PUMP)


def test_brand_present_no_note():
    assert metacog.detail_note("What brand is the well pump?", ["The well pump is a Grundfos, brand new in 2023."]) == ""


def test_year_asked_and_year_present():
    assert metacog.detail_note("What year was the pump installed?", PUMP) == ""      # 2008 is in the notes
    assert "year" in metacog.detail_note("When was the lake cabin built?", ["Marta Quill has a lake cabin with a red door."])


def test_phone_price_breed_name_builder():
    notes = ["Denny Quill repairs clocks in a shop on Alder Street.", "The hens live in the chicken coop.", "The boat shed is old."]
    assert "phone number" in metacog.detail_note("What is Denny Quill's phone number?", notes)
    assert "price" in metacog.detail_note("How much did the blue canoe cost?", ["Marta keeps a blue canoe at the lake."])
    assert "breed" in metacog.detail_note("What breed are the hens in the chicken coop?", notes)
    assert "name" in metacog.detail_note("What is the name of the youngest hen?", notes)
    assert "builder" in metacog.detail_note("Who built the old boat shed?", notes)


def test_phone_present_no_note():
    assert metacog.detail_note("What is Denny's phone number?", ["Denny's phone number is 555-0142."]) == ""


def test_nothing_found_never_fires():
    """A general-knowledge question with no related notes is answered or looked up as usual, never told 'I don't know'."""
    assert metacog.detail_note("What year was the Eiffel Tower built?", []) == ""
    assert metacog.detail_note("What brand is the well pump?", [""]) == ""


def test_not_a_detail_question():
    assert metacog.detail_note("Tell me about the well pump.", PUMP) == ""
    assert metacog.detail_note("Thanks, that helped.", PUMP) == ""
