from core import noaa


def test_weather_asks_all_trigger():
    for q in ["how's the weather", "hows the weather", "How is the weather?", "what are the current weather conditions", "what are the current conditions",
              "what's the weather like", "whats the weather", "what is the forecast", "current conditions", "what's it like outside", "whats it like outside",
              "show me the radar", "weather radar", "is it going to rain", "how cold is it", "give me the weather"]:
        assert noaa.is_weather_ask(q), q
    for q in ["tell me about the right to try law", "what is the capital of France", "how are you", "what are conditions for a loan"]:
        assert not noaa.is_weather_ask(q), q


def test_symbols():
    assert noaa.symbol("Sunny") == "☀️" and noaa.symbol("Clear", night=True) == "🌙" and noaa.symbol("Mostly Cloudy") == "☁️"
    assert noaa.symbol("Chance Rain Showers") == "🌧️" and noaa.symbol("Thunderstorms") == "⛈️" and noaa.symbol("Light Snow") == "❄️"
    assert noaa.symbol("Partly Sunny") == "⛅" and noaa.symbol("Patchy Fog") == "🌫️" and noaa.symbol("Mostly Sunny") == "🌤️"


def test_days_pair_day_and_night_and_ignore_a_small_rain_chance_in_the_symbol():
    def p(start, day, temp, sky, pop):
        return {"startTime": start, "isDaytime": day, "temperature": temp, "shortForecast": sky, "probabilityOfPrecipitation": {"value": pop}}
    d = noaa._days([p("2026-11-12T06:00", True, 59, "Mostly Sunny then Chance Rain Showers", 11), p("2026-11-12T18:00", False, 31, "Clear", 0),
                    p("2026-11-13T06:00", True, 48, "Rain", 80), p("2026-11-13T18:00", False, 30, "Cloudy", 20)])
    assert d[0]["day"] == "Today" and d[0]["hi"] == 59 and d[0]["lo"] == 31 and d[0]["emoji"] == "🌤️"
    assert d[1]["day"] == "Fri" and d[1]["emoji"] == "🌧️" and d[1]["rain"] == 80
    t = noaa._days([p("2026-11-12T18:00", False, 31, "Clear", 0)])
    assert t[0]["day"] == "Tonight" and t[0]["hi"] is None and t[0]["lo"] == 31


def test_mac_weather_endpoints_and_page(monkeypatch):
    from fastapi.testclient import TestClient
    from core.server import create_app
    fake = {"place": "Riverside, KY", "source": "NOAA National Weather Service", "now": {"temp": 44, "feels": 40, "sky": "Cloudy", "emoji": "☁️", "wind": 3,
            "wind_from": "northwest", "humidity": 80}, "days": [], "hours": [], "alerts": [],
            "radar": {"station": "KPAH", "image": "https://radar.weather.gov/ridge/standard/KPAH_0.gif", "page": "https://radar.weather.gov/station/kpah/standard", "label": "x"}}
    monkeypatch.setattr(noaa, "get", lambda http=None, with_alerts=True: dict(fake))
    c = TestClient(create_app())
    assert c.get("/api/weather").json()["now"]["emoji"] == "☁️"
    html = c.get("/weather.html").text
    assert "/api/weather/radar" in html and "radar" in html.lower()
