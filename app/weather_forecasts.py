import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Literal

from app.kakao import coordinate
from app.search_results import clean_text
from app.tool_schema import (
    MID_WEATHER_SOURCE, SHORT_WEATHER_SOURCE, DailyForecast, Forecast, Observation, WeatherPeriod, WeatherSource,
)
from app.weather_dates import KST
from app.weather_provider import WeatherRows

_PRECIPITATION = {0: "없음", 1: "비", 2: "비 또는 눈", 3: "눈", 4: "소나기", 5: "빗방울", 6: "빗방울 또는 눈날림", 7: "눈날림"}
_SKY = {1: "맑음", 3: "구름 많음", 4: "흐림"}
_RAIN_LEVEL = {"1": "약한 비", "2": "보통 비", "3": "강한 비"}
_MID_CHANGE = datetime(2026, 11, 26, 18, tzinfo=KST)
_SHORT_HOURS = (23, 20, 17, 14, 11, 8, 5, 2)


def observation_release(now: datetime) -> datetime:
    return (now - timedelta(minutes=10)).replace(minute=0, second=0, microsecond=0)


def ultra_release(now: datetime) -> datetime:
    return (now - timedelta(minutes=45)).replace(minute=30, second=0, microsecond=0)


def short_release(now: datetime) -> datetime:
    available = now - timedelta(minutes=10)
    for hour in _SHORT_HOURS:
        if hour <= available.hour:
            return available.replace(hour=hour, minute=0, second=0, microsecond=0)
    return available.replace(hour=23, minute=0, second=0, microsecond=0) - timedelta(days=1)


def short_last_day(release: datetime) -> date:
    return release.date() + timedelta(days=4 if release.hour >= 17 else 3)


def mid_release(now: datetime) -> datetime:
    evening = now.replace(hour=18, minute=0, second=0, microsecond=0)
    if now >= evening:
        return evening
    if now < _MID_CHANGE and now.hour >= 6:
        return evening.replace(hour=6)
    return evening - timedelta(days=1)


def mid_days(release: datetime) -> range:
    return range(4 if release.hour == 6 and release < _MID_CHANGE else 5, 11)


def source(service: Literal["observation", "ultra_short", "short", "mid"], release: datetime,
           area: str | None) -> WeatherSource:
    return WeatherSource(service=service, issued_at=release,
                         url=MID_WEATHER_SOURCE if service == "mid" else SHORT_WEATHER_SOURCE, area=area)


def _percent(value: object) -> int | None:
    number = coordinate(value, 100)
    return int(number) if number is not None and number >= 0 and number.is_integer() else None


def _base_rows(rows: WeatherRows, release: datetime):
    date_key, time_key = release.strftime("%Y%m%d"), release.strftime("%H%M")
    return (row for row in rows if str(row.get("baseDate")) == date_key and str(row.get("baseTime")).zfill(4) == time_key
            and isinstance(row.get("category"), str))


def observation_from(rows: WeatherRows, release: datetime, area: str | None) -> Observation | None:
    values = {row["category"]: row.get("obsrValue") for row in _base_rows(rows, release)}
    temperature = coordinate(values.get("T1H"), 100)
    humidity = _percent(values.get("REH"))
    precipitation = _PRECIPITATION.get(_percent(values.get("PTY")))
    wind = coordinate(values.get("WSD"), 250)
    rain = coordinate(values.get("RN1"), 899)
    wind = wind if wind is not None and wind >= 0 else None
    rain = rain if rain is not None and rain >= 0 else None
    if all(value is None for value in (temperature, humidity, precipitation, wind, rain)):
        return None
    return Observation(observed_at=release, temperature_c=temperature, humidity_percent=humidity, precipitation=precipitation,
                       wind_speed_mps=wind, precipitation_mm_1h=rain,
                       source=source("observation", release, area))


def _valid_at(row: dict) -> datetime | None:
    day = str(row.get("fcstDate"))
    clock = str(row.get("fcstTime")).zfill(4)
    if not re.fullmatch(r"\d{8}", day) or not re.fullmatch(r"\d{4}", clock):
        return None
    try:
        if clock == "2400":
            return datetime.strptime(day, "%Y%m%d").replace(tzinfo=KST) + timedelta(days=1)
        return datetime.strptime(day + clock, "%Y%m%d%H%M").replace(tzinfo=KST)
    except ValueError:
        return None


def _rain_amount(value: object, *, extended: bool) -> str | None:
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return None
    text = str(value).strip()
    if extended and text in _RAIN_LEVEL:
        return _RAIN_LEVEL[text]
    if text in {"0", "0.0", "-", "강수없음", "강수 없음"}:
        return "강수 없음"
    if re.fullmatch(r"[0-9]{1,3}(?:\.\d+)?(?:\s*~\s*[0-9]{1,3}(?:\.\d+)?)?\s*mm(?:\s*(?:미만|이상))?", text):
        return text
    number = coordinate(value, 600)
    return f"{text}mm" if not extended and number is not None and number > 0 else None


def short_forecasts(rows: WeatherRows, release: datetime, area: str | None, selected: set[date], now: datetime, *,
                    ultra: bool = False) -> dict[date, DailyForecast]:
    windows: dict[datetime, dict[str, object]] = defaultdict(dict)
    days: dict[date, DailyForecast] = {}
    evidence = source("ultra_short" if ultra else "short", release, area)
    for row in _base_rows(rows, release):
        valid = _valid_at(row)
        if valid is None or valid.date() not in selected or (not ultra and valid.date() > short_last_day(release)):
            continue
        key, value = row["category"], row.get("fcstValue")
        if key in {"TMN", "TMX"}:
            temperature = coordinate(value, 100)
            if temperature is not None:
                day = days.setdefault(valid.date(), DailyForecast(date=valid.date()))
                if key == "TMN":
                    day.minimum_c, day.minimum_source = temperature, evidence
                else:
                    day.maximum_c, day.maximum_source = temperature, evidence
        elif release < valid and valid >= now.replace(minute=0, second=0, microsecond=0):
            windows[valid][key] = value
    for valid, values in sorted(windows.items()):
        forecast = Forecast(
            valid_at=valid, source=evidence, temperature_c=coordinate(values.get("T1H" if ultra else "TMP"), 100),
            precipitation_probability_percent=_percent(values.get("POP")), sky=_SKY.get(_percent(values.get("SKY"))),
            precipitation=_PRECIPITATION.get(_percent(values.get("PTY"))),
            precipitation_amount=_rain_amount(values.get("RN1" if ultra else "PCP"),
                                                extended=not ultra and valid.date() == short_last_day(release)),
        )
        if any(value is not None for value in (forecast.temperature_c, forecast.precipitation_probability_percent, forecast.sky,
                                                forecast.precipitation, forecast.precipitation_amount)):
            days.setdefault(valid.date(), DailyForecast(date=valid.date())).hourly.append(forecast)
    return days


def mid_forecasts(land: dict, temperatures: dict, release: datetime, land_name: str | None,
                  temperature_name: str | None, selected: set[date]) -> dict[date, DailyForecast]:
    result = {}
    land_source = source("mid", release, land_name)
    temperature_source = source("mid", release, temperature_name)
    for offset in mid_days(release):
        day = release.date() + timedelta(days=offset)
        if day not in selected:
            continue
        low = coordinate(temperatures.get(f"taMin{offset}"), 100)
        high = coordinate(temperatures.get(f"taMax{offset}"), 100)
        periods = []
        for suffix, label in (("Am", "am"), ("Pm", "pm")) if offset <= 7 else (("", "day"),):
            conditions = clean_text(land.get(f"wf{offset}{suffix}"), 60)
            probability = _percent(land.get(f"rnSt{offset}{suffix}"))
            if conditions or probability is not None:
                periods.append(WeatherPeriod(period=label, conditions=conditions or None, precipitation_probability_percent=probability))
        if low is not None or high is not None or periods:
            result[day] = DailyForecast(
                date=day, minimum_c=low, maximum_c=high, minimum_source=temperature_source if low is not None else None,
                maximum_source=temperature_source if high is not None else None, periods=periods,
                period_source=land_source if periods else None,
            )
    return result


def days_with_data(days: dict[date, DailyForecast]) -> list[DailyForecast]:
    result = []
    for day in sorted(days.values(), key=lambda value: value.date):
        if day.minimum_c is not None and day.maximum_c is not None and day.minimum_c > day.maximum_c:
            day.minimum_c = day.maximum_c = day.minimum_source = day.maximum_source = None
        hour_probabilities = [hour.precipitation_probability_percent for hour in day.hourly if hour.precipitation_probability_percent is not None]
        period_probabilities = [period.precipitation_probability_percent for period in day.periods
                                if period.precipitation_probability_percent is not None]
        if hour_probabilities:
            day.precipitation_probability_percent, day.precipitation_probability_basis = max(hour_probabilities), "hourly_max"
        elif period_probabilities:
            day.precipitation_probability_percent = max(period_probabilities)
            day.precipitation_probability_basis = "day" if day.periods[0].period == "day" else "period_max"
        for period in ("am", "pm"):
            hours = [hour for hour in day.hourly if (hour.valid_at.hour < 12) == (period == "am")]
            labels = [", ".join(label for label in (hour.sky, hour.precipitation if hour.precipitation != "없음" else None)
                                if label) for hour in hours]
            conditions = " → ".join(dict.fromkeys(filter(None, labels)))
            probability = max((hour.precipitation_probability_percent for hour in hours
                               if hour.precipitation_probability_percent is not None), default=None)
            if conditions or probability is not None:
                day.hourly_periods.append(WeatherPeriod(period=period, conditions=conditions or None,
                                                        precipitation_probability_percent=probability))
        if day.hourly or day.periods or day.minimum_c is not None or day.maximum_c is not None:
            result.append(day)
    return result
