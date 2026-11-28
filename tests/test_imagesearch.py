from core import imagesearch as i


def test_world_pictures_are_found():
    assert i.subject("Show me a picture of the Eiffel Tower on my tablet") == "Eiffel Tower"
    assert i.subject("what does a pangolin look like") == "pangolin"
    assert i.subject("pull up an image of the Nashville skyline please") == "Nashville skyline"


def test_own_life_stays_with_the_photo_collection():
    assert i.subject("show me a picture of my cats") is None
    assert i.subject("find a photo of the loved one") is None
    assert i.subject("show me pictures from our trip") is None


def test_only_wikimedia_pictures_are_proxied():
    assert i.allowed_image("https://upload.wikimedia.org/a/b.jpg")
    assert not i.allowed_image("https://evil.example/a.jpg")
    assert not i.allowed_image("http://upload.wikimedia.org/a.jpg")
    assert not i.allowed_image("https://upload.wikimedia.org.evil.com/a.jpg")


def test_spoken_line():
    assert "couldn't find" in i.spoken([], "zzz")
    assert i.spoken([{"title": "Eiffel Tower", "snippet": "It is a tower. It is in Paris. More."}], "x").startswith("Here's Eiffel Tower. It is a tower.")
