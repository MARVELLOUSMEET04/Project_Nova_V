"""Free-first weather lookup skill using Open-Meteo (no API key required)."""

from __future__ import annotations

import json
from typing import Any, Callable
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


WMO_WEATHER_CODES = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


def _default_fetch_json(url: str) -> dict[str, Any]:
    request = Request(url, headers={"User-Agent": "NOVA-Assistant/0.2"})
    with urlopen(request, timeout=6) as response:
        return json.load(response)


class WeatherSkill:
    """Fetch current weather and today's high/low for a city without paid keys."""

    def __init__(self, fetch_json: Callable[[str], dict[str, Any]] | None = None):
        self._fetch_json = fetch_json or _default_fetch_json

    def execute(self, location: str) -> str:
        if not isinstance(location, str) or not location.strip():
            raise ValueError("Specify a city or location, for example: `weather in Mumbai`.")
        place = location.strip()
        if len(place) > 120:
            raise ValueError("Location name must be 120 characters or fewer.")

        geocode_url = (
            "https://geocoding-api.open-meteo.com/v1/search"
            f"?name={quote(place)}&count=1&language=en&format=json"
        )
        try:
            geo = self._fetch_json(geocode_url)
        except (OSError, URLError, ValueError, json.JSONDecodeError) as error:
            return f"Couldn't reach the weather service: {error}"

        results = geo.get("results") or []
        if not results:
            return f"I couldn't find a location named '{place}'."

        top = results[0]
        lat = top["latitude"]
        lon = top["longitude"]
        name_parts = [part for part in (top.get("name"), top.get("admin1"), top.get("country")) if part]
        display_name = ", ".join(dict.fromkeys(name_parts))

        forecast_url = (
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m"
            "&daily=temperature_2m_max,temperature_2m_min"
            "&timezone=auto&forecast_days=1"
        )
        try:
            forecast = self._fetch_json(forecast_url)
        except (OSError, URLError, ValueError, json.JSONDecodeError) as error:
            return f"Found {display_name}, but couldn't fetch the forecast: {error}"

        current = forecast.get("current") or {}
        daily = forecast.get("daily") or {}
        temp_c = current.get("temperature_2m")
        feels_c = current.get("apparent_temperature")
        humidity = current.get("relative_humidity_2m")
        wind = current.get("wind_speed_10m")
        code = current.get("weather_code")
        condition = WMO_WEATHER_CODES.get(code, f"Weather code {code}")

        highs = daily.get("temperature_2m_max") or []
        lows = daily.get("temperature_2m_min") or []
        range_text = (
            f" | Today's range: {lows[0]}°C to {highs[0]}°C"
            if highs and lows
            else ""
        )
        return (
            f"Weather for {display_name}: {condition}, {temp_c}°C "
            f"(feels like {feels_c}°C), humidity {humidity}%, wind {wind} km/h{range_text}."
        )
