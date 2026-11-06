"""Weather from Open-Meteo (free, no API key)."""

import time

import httpx

CODES = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers",
    82: "violent showers", 85: "snow showers", 86: "heavy snow showers", 95: "thunderstorm",
    96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}

_geo_cache: dict[str, dict] = {}
_wx_cache: dict[str, tuple[float, dict]] = {}


async def _geocode(client: httpx.AsyncClient, city: str) -> dict:
    key = city.lower()
    if key not in _geo_cache:
        r = await client.get(
            "https://geocoding-api.open-meteo.com/v1/search", params={"name": city, "count": 1, "language": "en"}
        )
        r.raise_for_status()
        results = r.json().get("results") or []
        if not results:
            raise ValueError(f"I couldn't find a place called {city}.")
        g = results[0]
        _geo_cache[key] = {
            "name": g["name"], "country": g.get("country", ""), "lat": g["latitude"], "lon": g["longitude"],
        }
    return _geo_cache[key]


async def get_weather(city: str, max_age: float = 600) -> dict:
    if not city:
        raise ValueError("No city set. Ask the user which city they're in, or set it in the dashboard settings.")
    cached = _wx_cache.get(city.lower())
    if cached and time.time() - cached[0] < max_age:
        return cached[1]
    async with httpx.AsyncClient(timeout=10) as client:
        place = await _geocode(client, city)
        r = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": place["lat"], "longitude": place["lon"], "timezone": "auto", "forecast_days": 3,
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
            },
        )
        r.raise_for_status()
        d = r.json()
    cur, daily = d["current"], d["daily"]
    result = {
        "place": f"{place['name']}, {place['country']}".strip(", "),
        "temp": round(cur["temperature_2m"]),
        "feels_like": round(cur["apparent_temperature"]),
        "humidity": cur["relative_humidity_2m"],
        "wind_kmh": round(cur["wind_speed_10m"]),
        "condition": CODES.get(cur["weather_code"], "unknown"),
        "code": cur["weather_code"],
        "days": [
            {
                "date": daily["time"][i],
                "max": round(daily["temperature_2m_max"][i]),
                "min": round(daily["temperature_2m_min"][i]),
                "rain_chance": daily["precipitation_probability_max"][i],
                "condition": CODES.get(daily["weather_code"][i], "unknown"),
                "code": daily["weather_code"][i],
            }
            for i in range(len(daily["time"]))
        ],
    }
    _wx_cache[city.lower()] = (time.time(), result)
    return result
