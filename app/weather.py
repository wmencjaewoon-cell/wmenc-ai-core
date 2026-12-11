import asyncio
import re
from collections.abc import Awaitable
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from uuid import UUID

from app.config import Settings
from app.errors import ApiError
from app.kakao import KakaoLocalClient
from app.search_results import clean_text
from app.supabase import SupabaseSession
from app.tool_schema import (
    MID_WEATHER_SOURCE, SHORT_WEATHER_SOURCE, DailyForecast, Forecast, Observation, WeatherIssue, WeatherOutlook, WeatherResult,
)
from app.system_context import SystemContext
from app.user_api import auth_required
from app.user_context import UserContextService, coarse_region
from app.user_schema import ChatLocation, LocationInput
from app.weather_dates import KST, WeatherDays, weather_days
from app.weather_forecasts import (
    days_with_data, mid_days, mid_forecasts, mid_release, observation_from, observation_release,
    short_forecasts, short_last_day, short_release, source, ultra_release,
)
from app.weather_provider import KMAProvider, MidEndpoint, ShortEndpoint, WeatherPayload
from app.weather_regions import Grid, WeatherArea, coordinate_area, named_weather_region, weather_area

_TERMINAL_PROVIDER_ERRORS = {"kma_credentials", "kma_quota", "kma_local_rate_limited", "kma_invalid_request",
                             "kma_service_unavailable", "kma_key_encoding"}
_PERIOD_LABELS = {"am": "오전", "pm": "오후", "day": "하루"}
_POP_LABELS = {"day": "하루 강수 확률", "period_max": "오전·오후 중 최고 강수 확률", "hourly_max": "제공 시간대 중 최고 강수 확률"}
_HOME = re.compile(r"(?:우리|내|제)\s*집|등록한\s*집|선택한\s*집")
_CURRENT = re.compile(r"내\s*주변|현재\s*위치|지금\s*있는\s*곳")
_SITE = re.compile(r"(?:공사|시공|선택한)\s*현장")
_SAVED = re.compile(r"대표\s*동네|(?:우리|내|제)\s*동네")
_WORK_SCHEDULE = re.compile(r"일정|언제|날짜|좋은\s*날|추천")


def _record_issue(result: WeatherResult, issue: WeatherIssue) -> None:
    result.errors.append(issue.code)
    result.issues.append(issue)


def _can_retry(issue: WeatherIssue | None) -> bool:
    return issue is None or issue.code == "kma_no_data"


def _range_for(day: DailyForecast) -> str:
    return " · ".join(label for label in (
        f"최저 {day.minimum_c:g}°C" if day.minimum_c is not None else "",
        f"최고 {day.maximum_c:g}°C" if day.maximum_c is not None else "",
    ) if label)


def _copy_extrema(current: DailyForecast, fallback: DailyForecast) -> None:
    if current.minimum_c is None:
        current.minimum_c, current.minimum_source = fallback.minimum_c, fallback.minimum_source
    if current.maximum_c is None:
        current.maximum_c, current.maximum_source = fallback.maximum_c, fallback.maximum_source


def _has_short_probability(day: DailyForecast) -> bool:
    return any(hour.precipitation_probability_percent is not None for hour in day.hourly)


def _needs_mid_fields(day: DailyForecast | None) -> bool:
    return day is None or day.minimum_c is None or day.maximum_c is None or not _has_short_probability(day)


class KMAWeather:
    def __init__(self, settings: Settings, kakao: KakaoLocalClient) -> None:
        self._provider = KMAProvider(settings)
        self._kakao = kakao

    @property
    def enabled(self) -> bool:
        return self._provider.enabled

    async def aclose(self) -> None:
        await self._provider.aclose()

    async def _named_area(self, name: str) -> WeatherArea:
        selected = weather_area(name)
        if selected.grid is not None or selected.mid.station is not None or not self._kakao.enabled:
            return selected
        # Only a public administrative area is sent to the geocoder.
        region = coarse_region(name)
        if region == name or name.endswith("역"):
            point = await self._kakao.geocode_region(name)
            if point:
                return coordinate_area(*point, name=name)
        return selected

    async def _app_area(self, item: ChatLocation) -> WeatherArea:
        name = coarse_region(item.address)
        if item.latitude is not None and item.longitude is not None:
            area = coordinate_area(item.latitude, item.longitude, name=name)
        else:
            area = await self._named_area(name) if name else WeatherArea(None)
        return replace(area, location_source=item.source)

    async def _locate(
        self, question: str, location: LocationInput | None, user: SupabaseSession | None, home_id: UUID | None,
    ) -> WeatherArea:
        if named := named_weather_region(question):
            return replace(await self._named_area(named), location_source="selected_region")
        entries = location if isinstance(location, list) else [location] if location else []
        selected = {item.source: item for item in entries if item.source != "current" or item.consent}
        if len({item.source for item in entries}) != len(entries):
            raise ApiError(400, "duplicate_location_source", "같은 유형의 위치는 한 개만 보내 주세요.")
        if _CURRENT.search(question):
            return await self._app_area(selected["current"]) if "current" in selected else WeatherArea(None, location_source="current")
        if _HOME.search(question) or home_id is not None:
            if user is None:
                raise auth_required()
            point = await UserContextService(user).home_coordinates(home_id)
            area = coordinate_area(*point) if point else WeatherArea(None)
            return replace(area, name="등록한 집" if point else None, location_source="home")
        if _SITE.search(question):
            return await self._app_area(selected["work_site"]) if "work_site" in selected else WeatherArea(None, location_source="work_site")
        if not _SAVED.search(question):
            for provider in ("selected_region", "current", "work_site"):
                if item := selected.get(provider):
                    return await self._app_area(item)
        if user is not None:
            saved = await UserContextService(user).saved_region()
            if saved.region and saved.region.region_name:
                return replace(await self._named_area(saved.region.region_name), location_source="representative_region")
        return WeatherArea(None)

    async def _recent_short(self, endpoint: ShortEndpoint, release: datetime,
                            previous: datetime, grid: Grid) -> tuple[datetime, WeatherPayload]:
        payload = await self._provider.short(endpoint, release, grid)
        if payload[0] or not _can_retry(payload[1]):
            return release, payload
        rows, issue = await self._provider.short(endpoint, previous, grid)
        if not rows:
            return release, (rows, issue) if issue and not _can_retry(issue) else payload
        return previous, (rows, issue or WeatherIssue(endpoint=endpoint, code="kma_previous_issuance"))

    async def _observation(self, now: datetime, grid: Grid, area: str | None) -> tuple[Observation | None, WeatherIssue | None]:
        release = observation_release(now)
        actual, (rows, issue) = await self._recent_short("getUltraSrtNcst", release, release - timedelta(hours=1), grid)
        return observation_from(rows, actual, area), issue

    async def _village(self, now: datetime, grid: Grid, area: str | None,
                       dates: set[date]) -> tuple[dict[date, DailyForecast], list[WeatherIssue]]:
        latest = short_release(now)
        earlier = short_release(latest - timedelta(minutes=1))
        release, (rows, issue) = await self._recent_short("getVilageFcst", latest, earlier, grid)
        days = short_forecasts(rows, release, area, dates, now)
        issues = [issue] if issue else []
        today = now.date()
        today_slice = days.get(today)
        morning = now.replace(hour=2, minute=0, second=0, microsecond=0)
        if today in dates and release > morning and (issue is None or issue.code == "kma_previous_issuance") and (today_slice is None
            or today_slice.minimum_c is None or today_slice.maximum_c is None):
            early_rows, error = await self._provider.short("getVilageFcst", morning, grid)
            early = short_forecasts(early_rows, morning, area, {today}, now).get(today)
            if error:
                issues.append(error)
            if early:
                day = days.setdefault(today, DailyForecast(date=today))
                if early.minimum_c is not None and early.maximum_c is not None:
                    day.minimum_c, day.minimum_source = early.minimum_c, early.minimum_source
                    day.maximum_c, day.maximum_source = early.maximum_c, early.maximum_source
                else:
                    _copy_extrema(day, early)
        return days, issues

    async def _ultra(self, now: datetime, grid: Grid, area: str | None,
                     dates: set[date]) -> tuple[dict[date, DailyForecast], WeatherIssue | None]:
        release = ultra_release(now)
        actual, (rows, issue) = await self._recent_short("getUltraSrtFcst", release, release - timedelta(hours=1), grid)
        return short_forecasts(rows, actual, area, dates, now, ultra=True), issue

    async def _recent_mid(self, endpoint: MidEndpoint, release: datetime, selector: str | int,
                          now: datetime) -> tuple[datetime, WeatherPayload]:
        payload = await self._provider.mid(endpoint, release, selector)
        if payload[0] or not _can_retry(payload[1]):
            return release, payload
        previous = mid_release(release - timedelta(minutes=1))
        age = now - previous
        if age <= timedelta(hours=24):
            earlier = await self._provider.mid(endpoint, previous, selector)
        elif age <= timedelta(hours=24, minutes=15):
            earlier = self._provider.cached_previous_mid(endpoint, previous, selector)
        else:
            earlier = None
        if earlier and earlier[0]:
            return previous, (earlier[0], earlier[1] or WeatherIssue(endpoint=endpoint, code="kma_previous_issuance"))
        return release, payload

    async def _medium(self, release: datetime, place: WeatherArea, dates: set[date], now: datetime,
                      result: WeatherResult) -> dict[date, DailyForecast]:
        mid = place.mid
        calls: dict[MidEndpoint, str | int] = {}
        if mid.land_code:
            calls["getMidLandFcst"] = mid.land_code
        if mid.temperature_code:
            calls["getMidTa"] = mid.temperature_code
        if mid.station:
            calls["getMidFcst"] = mid.station
        if not calls:
            _record_issue(result, WeatherIssue(code="kma_mid_region_required"))
            return {}
        responses = await asyncio.gather(*(self._recent_mid(endpoint, release, value, now) for endpoint, value in calls.items()))
        records = {}
        for (endpoint, value), (issued, (rows, issue)) in zip(calls.items(), responses, strict=True):
            if issue:
                _record_issue(result, issue)
            if endpoint == "getMidFcst":
                record = next((row for row in rows if str(row.get("stnId", value)) == str(value) and row.get("wfSv")), {})
            else:
                record = next((row for row in rows if row.get("regId", row.get("regid")) == value), {})
            if not record and not issue:
                _record_issue(result, WeatherIssue(endpoint=endpoint, code="kma_no_data" if not rows else "kma_region_mismatch"))
            records[endpoint] = (issued, record)
        outlook_issue, outlook = records.get("getMidFcst", (release, {}))
        overview = clean_text(outlook.get("wfSv"), 1000)
        if overview:
            result.outlook = WeatherOutlook(text=overview, source=source("mid", outlook_issue, mid.land_name or place.name))
        land_issue, land = records.get("getMidLandFcst", (release, {}))
        temp_issue, temperatures = records.get("getMidTa", (release, {}))
        days = mid_forecasts(land, {}, land_issue, mid.land_name, None, dates)
        for day, forecast in mid_forecasts({}, temperatures, temp_issue, None, mid.temperature_name, dates).items():
            _copy_extrema(days.setdefault(day, forecast), forecast)
        return days

    async def report(
        self, question: str, location: LocationInput | None, context: SystemContext, *,
        user: SupabaseSession | None = None, home_id: UUID | None = None,
    ) -> WeatherResult:
        with self._provider.measure_cache() as counts:
            result = await self._report(question, location, context, user, home_id)
        result._cache = counts
        return result

    async def _report(
        self, question: str, location: LocationInput | None, context: SystemContext,
        user: SupabaseSession | None, home_id: UUID | None,
    ) -> WeatherResult:
        now = context.now.astimezone(KST)
        period = weather_days(question, now)
        result = WeatherResult(status="unavailable", forecast_date=period.start, requested_start_date=period.start,
                               requested_end_date=period.end)
        if period.hour is not None and not period.invalid:
            result.requested_forecast_at = datetime.combine(period.start, time(period.hour, period.minute), tzinfo=KST)
        max_date = now.date() + timedelta(days=10)
        if period.invalid or period.start < now.date() or period.end > max_date:
            _record_issue(result, WeatherIssue(code="kma_invalid_date" if period.invalid else "kma_date_out_of_range"))
        first, last = max(period.start, now.date()), min(period.end, max_date)
        if period.invalid or first > last:
            return result
        if not self.enabled:
            result.status = "unconfigured"
            result.area = named_weather_region(question)
            _record_issue(result, WeatherIssue(code="kma_unconfigured"))
            return result
        try:
            place = await self._locate(question, location, user, home_id)
        except ApiError as error:
            if error.status_code in {400, 401, 403}:
                raise
            _record_issue(result, WeatherIssue(code=error.detail.code))
            return result
        result.area = place.name
        result.location_source = place.location_source
        if place.grid is None and not place.mid.available:
            result.status = "location_required"
            return result

        dates = {first + timedelta(days=offset) for offset in range((last - first).days + 1)}
        today = now.date()
        medium_release = mid_release(now)
        medium_window = {medium_release.date() + timedelta(days=offset) for offset in mid_days(medium_release)}
        village_window = {day for day in dates if day <= short_last_day(short_release(now))} if place.grid else set()
        medium_needed = (dates - village_window) & medium_window
        if medium_needed and not village_window:
            result.source_url = MID_WEATHER_SOURCE
        medium_job = asyncio.create_task(self._medium(medium_release, place, dates, now, result)) if medium_needed else None
        try:
            days = await self._available_short(now, place, dates, village_window, period, result)
            if medium_job is not None:
                medium = await medium_job
            elif any(_needs_mid_fields(days.get(day)) for day in dates & medium_window):
                medium = await self._medium(medium_release, place, dates, now, result)
            else:
                medium = {}
        finally:
            if medium_job is not None:
                if not medium_job.done():
                    medium_job.cancel()
                await asyncio.gather(medium_job, return_exceptions=True)
        for day, forecast in medium.items():
            prior = days.setdefault(day, forecast)
            if prior is not forecast:
                _copy_extrema(prior, forecast)
                if not _has_short_probability(prior):
                    prior.periods, prior.period_source = forecast.periods, forecast.period_source

        result.daily_forecasts = days_with_data(days)
        result.missing_dates = sorted(dates - {day.date for day in result.daily_forecasts})
        if any(day > max(medium_window) and day not in village_window for day in result.missing_dates):
            _record_issue(result, WeatherIssue(code="kma_forecast_not_published"))
        if result.requested_forecast_at and result.daily_forecasts and not any(
            forecast.valid_at == result.requested_forecast_at for day in result.daily_forecasts for forecast in day.hourly
        ):
            _record_issue(result, WeatherIssue(code="kma_hour_unavailable"))
        if not result.daily_forecasts and not result.observation and not result.outlook:
            if not result.errors:
                _record_issue(result, WeatherIssue(code="kma_no_data"))
            return result
        complete = not (result.errors or result.missing_dates or (today in dates and not result.observation))
        result.status = "success" if complete and all(
            day.minimum_c is not None and day.maximum_c is not None and day.precipitation_probability_percent is not None
            for day in result.daily_forecasts
        ) else "partial"
        self._legacy_fields(result)
        return result

    async def _available_short(self, now: datetime, place: WeatherArea, dates: set[date], village_days: set[date],
                               period: WeatherDays, result: WeatherResult) -> dict[date, DailyForecast]:
        if place.grid is None or not village_days:
            return {}
        today = now.date()
        # Issue lookups run together while KMAProvider coalesces identical provider requests.
        village_job = self._village(now, place.grid, place.name, village_days)
        observation_job: Awaitable = (self._observation(now, place.grid, place.name) if today in dates else _empty_observation())
        ultra_job: Awaitable = (self._ultra(now, place.grid, place.name, dates) if period.near_term else _empty_ultra())
        (days, issues), (result.observation, observation_issue), (ultra, ultra_issue) = await asyncio.gather(
            village_job, observation_job, ultra_job,
        )
        if observation_issue:
            _record_issue(result, observation_issue)
        if today in dates and not period.near_term and (today not in days or not days[today].hourly):
            if not any(issue.code in _TERMINAL_PROVIDER_ERRORS for issue in issues):
                ultra, ultra_issue = await self._ultra(now, place.grid, place.name, dates)
        if ultra_issue:
            _record_issue(result, ultra_issue)
        for issue in issues:
            _record_issue(result, issue)
        for day, forecast in ultra.items():
            if day not in days:
                days[day] = forecast
                continue
            hours = {hour.valid_at: hour for hour in days[day].hourly}
            for hour in forecast.hourly:
                existing = hours.get(hour.valid_at)
                if existing is None or existing.precipitation_probability_percent is None or hour.precipitation_probability_percent is not None:
                    hours[hour.valid_at] = hour
            days[day].hourly = sorted(hours.values(), key=lambda hour: hour.valid_at)
        return days

    @staticmethod
    def _legacy_fields(result: WeatherResult) -> None:
        day = next((day for day in result.daily_forecasts if day.date == result.requested_start_date), None)
        if day:
            result.minimum_c, result.maximum_c = day.minimum_c, day.maximum_c
            times = {item.issued_at for item in (day.minimum_source, day.maximum_source) if item}
            if len(times) == 1:
                result.temperature_range_issued_at = next(iter(times))
            hours = _selected_hours(day, result.requested_forecast_at)
            if hours:
                first_source = hours[0].source
                result.forecast_issued_at = first_source.issued_at if first_source else None
                result.forecasts = [hour for hour in hours if hour.source == first_source][:4]
        if not result.observation and not any(day.hourly for day in result.daily_forecasts) and _mid_only(result):
            result.source_url = MID_WEATHER_SOURCE


async def _empty_observation() -> tuple[None, None]:
    return None, None


async def _empty_ultra() -> tuple[dict[date, DailyForecast], None]:
    return {}, None


def _selected_hours(day: DailyForecast, requested: datetime | None) -> list[Forecast]:
    if requested is None:
        return day.hourly
    exact = [hour for hour in day.hourly if hour.valid_at == requested]
    if exact:
        return exact
    closest = sorted(day.hourly, key=lambda hour: abs(hour.valid_at - requested))[:2]
    return sorted(closest, key=lambda hour: hour.valid_at)


def _mid_only(result: WeatherResult) -> bool:
    sources = [item for day in result.daily_forecasts for item in (day.minimum_source, day.maximum_source, day.period_source) if item]
    return all(evidence.service == "mid" for evidence in sources)


_WEATHER_ERRORS = {
    "kma_unconfigured": "기상청 관측·예보 조회가 아직 설정되지 않았습니다.",
    "kma_credentials": "이 기상청 API의 이용 승인 또는 인증 상태를 확인해 주세요.",
    "kma_key_encoding": "기상청 일반 인증키 형식이 올바르지 않습니다. 공공데이터포털의 일반 인증키 설정을 확인해 주세요.",
    "kma_quota": "기상청 API의 호출 한도에 도달했습니다.",
    "kma_local_rate_limited": "날씨 조회 요청이 몰려 잠시 뒤 다시 확인할 수 있습니다.",
    "kma_timeout": "기상청 응답 시간이 초과됐습니다.",
    "kma_unavailable": "기상청 API에 연결하지 못했습니다.",
    "kma_no_data": "해당 시점에 공개된 관측·예보 자료가 없습니다.",
    "kma_invalid_response": "기상청 응답 형식을 확인하지 못했습니다.",
    "kma_incomplete_response": "기상청이 반환한 예보 일부만 확인했습니다.",
    "kma_invalid_request": "기상청에서 요청 조건을 받아들이지 않았습니다.",
    "kma_invalid_date": "날짜 또는 조회 시각을 확인해 주세요.",
    "kma_date_out_of_range": "현재 공개 예보 범위에 포함되지 않은 날짜가 있습니다.",
    "kma_hour_unavailable": "요청한 시각의 별도 예보가 없어 제공된 예보 시각이나 시간 구간을 표시합니다.",
    "kma_forecast_not_published": "최근 발표에 포함되지 않은 날짜는 이후 발표에서 확인할 수 있습니다.",
    "kma_previous_issuance": "최신 발표 자료가 아직 제공되지 않아 확인한 이전 발표분을 표시합니다.",
    "kma_mid_region_required": "이 지역의 중기예보 구역을 확인할 수 없습니다. 시·군·구를 지정해 주세요.",
}
_WEATHER_ACCESS_ERRORS = {
    "access_denied": "해당 기상청 조회서비스의 활용 승인을 확인해 주세요.",
    "invalid_key": "기상청 인증키가 등록되지 않았습니다. 일반 인증키 설정을 확인해 주세요.",
    "key_suspended": "기상청 인증키가 일시 중지 상태입니다.",
    "key_expired": "기상청 인증키의 사용 기한이 만료됐습니다.",
    "source_ip_denied": "현재 서버 IP의 기상청 API 접근이 허용되지 않았습니다.",
    "unsigned_request": "기상청에서 이 요청의 인증 방식을 수락하지 않았습니다.",
}


def _error_lines(result: WeatherResult, default: str | None = None) -> list[str]:
    return list(dict.fromkeys(
        message for issue in result.issues
        if (message := _WEATHER_ACCESS_ERRORS.get(issue.category) or _WEATHER_ERRORS.get(issue.code, default))
    ))


def weather_work_advice(result: WeatherResult, question: str) -> str:
    guidance = ["### 공사 일정과 작업 전 확인 사항"]
    if not result.daily_forecasts:
        guidance.append("날짜별 예보를 확보하지 못해 날씨를 근거로 작업일을 추천할 수 없습니다.")
    elif _WORK_SCHEDULE.search(question):
        probabilities = [(day.precipitation_probability_percent, day.date) for day in result.daily_forecasts
                         if day.precipitation_probability_percent is not None]
        if probabilities:
            days = ", ".join(f"{day:%m월 %d일}" for _, day in sorted(probabilities)[:2])
            guidance.append(f"확인된 예보에서 강수 확률이 낮은 순으로 실외 작업 후보일은 **{days}**입니다.")
        else:
            guidance.append("날짜별 강수 확률을 확보하지 못해 실외 작업 후보일을 비교할 수 없습니다.")
    guidance.extend((
        "- 실외 작업 전 최신 예보·특보와 현장 상태를 다시 확인하세요.",
        "- 공법과 자재의 온도·습도 조건은 시방서와 제조사 지침에서 확인하세요.",
        "- 강수·강풍 등으로 안전 확보가 어렵다면 현장 책임자와 작업 연기를 검토하세요.",
    ))
    return "\n\n".join(guidance)


def weather_answer(result: WeatherResult) -> str:
    if result.status == "location_required":
        if result.location_source == "current":
            return "현재 위치 사용에 동의하거나 다른 지역을 지정해 주세요."
        if result.location_source == "home":
            return "날씨를 조회할 수 있도록 등록한 집의 위치를 확인해 주세요."
        if result.location_source == "work_site":
            return "날씨를 확인할 공사 현장의 위치나 행정구역을 지정해 주세요."
        return "날씨를 확인할 지역의 시·군·구 이름을 보내 주세요. 같은 이름이 여러 지역에 있으면 시·도를 함께 알려 주세요."
    if result.status in {"unconfigured", "unavailable"}:
        default = "기상청의 관측·예보 데이터를 현재 확인할 수 없습니다."
        return " ".join(_error_lines(result, default)) or default

    lines = [f"### {result.area or '선택한 지역'} 기상청 날씨"]
    if observation := result.observation:
        fields = [
            f"기온 {observation.temperature_c:g}°C" if observation.temperature_c is not None else "",
            f"습도 {observation.humidity_percent}%" if observation.humidity_percent is not None else "",
            f"강수 형태 {observation.precipitation}" if observation.precipitation is not None else "",
            f"풍속 {observation.wind_speed_mps:g}m/s" if observation.wind_speed_mps is not None else "",
            f"1시간 강수량 {observation.precipitation_mm_1h:g}mm" if observation.precipitation_mm_1h is not None else "",
        ]
        lines.append(f"- 관측 {observation.observed_at:%m/%d %H:%M} KST · " + ", ".join(filter(None, fields)))
    for day in result.daily_forecasts:
        details = [_range_for(day)]
        if day.precipitation_probability_percent is not None and day.precipitation_probability_basis:
            details.append(f"{_POP_LABELS[day.precipitation_probability_basis]} {day.precipitation_probability_percent}%")
        for period in day.periods:
            conditions = [period.conditions, f"강수 {period.precipitation_probability_percent}%" if period.precipitation_probability_percent is not None else ""]
            details.append(f"{_PERIOD_LABELS[period.period]} " + " ".join(filter(None, conditions)))
        lines.append(f"- {day.date:%Y-%m-%d} {day.weekday} · " + (" · ".join(filter(None, details)) or "시간대별 예보"))
        evidence = {}
        for item in (day.minimum_source, day.maximum_source, day.period_source, *(hour.source for hour in day.hourly)):
            if item:
                label = {"mid": "중기", "ultra_short": "초단기", "short": "단기"}.get(item.service, "관측")
                evidence[(item.service, item.issued_at, item.area)] = f"{label} {item.issued_at:%m/%d %H:%M} KST" + (f" · {item.area}" if item.area else "")
        if evidence:
            lines.append("  - 발표 " + " / ".join(evidence.values()))
    if len(result.daily_forecasts) == 1 and (forecasts := _selected_hours(result.daily_forecasts[0], result.requested_forecast_at)[:4]):
        lines.append("- 시간대별 예보")
        for forecast in forecasts:
            items = [forecast.sky, f"강수 {forecast.precipitation}" if forecast.precipitation else "", forecast.precipitation_amount,
                     f"{forecast.temperature_c:g}°C" if forecast.temperature_c is not None else "",
                     f"강수 확률 {forecast.precipitation_probability_percent}%" if forecast.precipitation_probability_percent is not None else ""]
            issued = f" · 발표 {forecast.source.issued_at:%m/%d %H:%M} KST" if forecast.source else ""
            lines.append(f"  - {forecast.valid_at:%m/%d %H:%M} · " + ", ".join(filter(None, items)) + issued)
    if outlook := result.outlook:
        area = f" · {outlook.source.area}" if outlook.source.area else ""
        lines.append(f"- 중기 전망 ({outlook.source.issued_at:%m/%d %H:%M} KST 발표{area}) · {outlook.text}")
    if result.missing_dates:
        lines.append("- 날짜별 자료 없음 · " + ", ".join(day.isoformat() for day in result.missing_dates))
    if result.errors:
        lines.extend(f"- {message}" for message in _error_lines(result))
    provider_links = []
    has_short = result.observation or any(
        day.hourly or any(item and item.service != "mid" for item in (day.minimum_source, day.maximum_source))
        for day in result.daily_forecasts
    )
    has_mid = result.outlook or any(
        item and item.service == "mid" for day in result.daily_forecasts for item in (day.period_source, day.minimum_source, day.maximum_source)
    )
    if has_short:
        provider_links.append(f"[기상청 단기예보]({SHORT_WEATHER_SOURCE})")
    if has_mid:
        provider_links.append(f"[기상청 중기예보]({MID_WEATHER_SOURCE})")
    if provider_links:
        lines.extend(("", " · ".join(provider_links)))
    return "\n".join(lines)
