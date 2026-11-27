"""Read-only daily forecast for a user-requested location."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field


class ForecastInput(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    days: int = Field(default=7, ge=1, le=16)


async def weather_forecast(latitude: float, longitude: float, days: int = 7) -> dict:
    """Get current daily forecasts by coordinates. Return local dates, WMO codes, highs/lows and precipitation probabilities with their source URL."""
    query = ForecastInput(latitude=latitude, longitude=longitude, days=days)
    fields = (
        "weather_code",
        "temperature_2m_max",
        "temperature_2m_min",
        "precipitation_probability_max",
    )
    params = {
        "latitude": query.latitude,
        "longitude": query.longitude,
        "forecast_days": query.days,
        "daily": ",".join(fields),
        "timezone": "auto",
    }
    async with httpx.AsyncClient(timeout=12) as client:
        response = await client.get("https://api.open-meteo.com/v1/forecast", params=params)
        response.raise_for_status()
    data = response.json()
    daily = data["daily"]
    dates = daily["time"]
    today = datetime.now(ZoneInfo(data["timezone"])).date()
    if (
        len(dates) != days
        or any((date.fromisoformat(day) - today).days != i for i, day in enumerate(dates))
        or any(len(daily[field]) != days for field in fields)
    ):
        raise ValueError("气象服务返回的日期或数据不完整，请重新获取当前预报")
    return {
        "source": str(response.url),
        "timezone": data["timezone"],
        "retrieved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "units": data["daily_units"],
        "daily": daily,
    }
