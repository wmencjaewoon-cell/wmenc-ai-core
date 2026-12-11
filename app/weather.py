import asyncio
import math
import re
from datetime import datetime, timedelta
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import httpx

from app.config import Settings
from app.errors import ApiError
from app.fresh_search import fresh_search
from app.kakao import KakaoLocalClient, coordinate
from app.provider_http import provider_json
from app.system_context import SystemContext
from app.tool_schema import Forecast, Observation, WeatherResult
from app.user_context import coarse_region
from app.user_schema import LocationInput

_KST = ZoneInfo("Asia/Seoul")
_CITY_GRIDS = {
    "서울": (60, 127), "부산": (98, 76), "대구": (89, 90), "인천": (55, 124), "광주": (58, 74),
    "대전": (67, 100), "울산": (102, 84), "세종": (66, 103), "제주": (52, 38),
}
_CITY_NAMES = {
    **{city: city for city in _CITY_GRIDS}, "서울특별시": "서울", "세종특별자치시": "세종", "제주시": "제주",
    **{city + "광역시": city for city in ("부산", "대구", "인천", "광주", "대전", "울산")},
}
_PERIOD = re.compile(r"(?<![가-힣])(?:오늘의?|내일의?|모레|지금|현재|이번\s*주)(?![가-힣])")
_PLACE = re.compile(r"(?P<area>[가-힣0-9·]{2,}(?:\s+[가-힣0-9·]{2,}){0,3})\s+(?:날씨|기온|일기\s*예보|기상\s*(?:특보|예보))")
_UNSPECIFIED_AREA = re.compile(r"우리|요즘|이번|최근|최신|어떤|오늘|내일|모레|여기|지금|현재|알려|아파트|오피스텔|빌라|빌딩")
_PRECIPITATION = {0: "없음", 1: "비", 2: "비 또는 눈", 3: "눈", 4: "소나기", 5: "빗방울", 6: "빗방울 또는 눈날림", 7: "눈날림"}
_SKY = {1: "맑음", 3: "구름 많음", 4: "흐림"}


def _grid(lat: float, lng: float) -> tuple[int, int] | None:
    if not 32 <= lat <= 44 or not 123 <= lng <= 133:
        return None
    # KMA's 5 km DFS grid uses Lambert conformal conic projection.
    first, second, origin_lat, origin_lng = map(math.radians, (30, 60, 38, 126))
    def angle(phi: float) -> float:
        return math.tan(math.pi / 4 + phi / 2)
    power = math.log(math.cos(first) / math.cos(second)) / math.log(angle(second) / angle(first))
    factor = angle(first) ** power * math.cos(first) / power
    earth_radius = 6371.00877 / 5
    origin_r = earth_radius * factor / angle(origin_lat) ** power
    radius = earth_radius * factor / angle(math.radians(lat)) ** power
    theta = (math.radians(lng) - origin_lng) * power
    return math.floor(radius * math.sin(theta) + 43.5), math.floor(origin_r - radius * math.cos(theta) + 136.5)


def _weather_area(question: str) -> str | None:
    text = _PERIOD.sub(" ", question)
    for match in _PLACE.finditer(text):
        words = match["area"].split()
        for start in range(len(words)):
            area = " ".join(words[start:])
            if coarse_region(area) == area or area in _CITY_NAMES:
                return area
        last = words[-1]
        if re.fullmatch(r"[가-힣]{2,8}", last) and not _UNSPECIFIED_AREA.search(last):
            return last
    return None


def _decimal(value: object, limit: int = 100) -> float | None:
    return coordinate(value, limit)


def _percent(value: object) -> int | None:
    number = _decimal(value)
    return int(number) if number is not None and number >= 0 and number.is_integer() else None


def _forecast_release(now: datetime) -> datetime:
    available = now - timedelta(minutes=10)
    for hour in (23, 20, 17, 14, 11, 8, 5, 2):
        if hour <= available.hour:
            return available.replace(hour=hour, minute=0, second=0, microsecond=0)
    return available.replace(hour=23, minute=0, second=0, microsecond=0) - timedelta(days=1)


def _values(rows: list[dict], release: datetime, *, observation: bool = False) -> dict:
    day, hour = release.strftime("%Y%m%d"), release.strftime("%H%M")
    return {row["category"]: row.get("obsrValue" if observation else "fcstValue") for row in rows
            if row.get("baseDate") == day and row.get("baseTime") == hour and isinstance(row.get("category"), str)}


class KMAWeather:
    def __init__(self, settings: Settings, kakao: KakaoLocalClient) -> None:
        self._key = settings.kma_service_key
        self._timeout = settings.provider_timeout
        self._kakao = kakao
        self._http = httpx.AsyncClient(
            base_url="https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/", trust_env=False,
            follow_redirects=False, timeout=self._timeout,
        ) if self._key is not None else None

    @property
    def enabled(self) -> bool:
        return self._http is not None

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    async def _locate(self, question: str, location: LocationInput | None) -> tuple[str | None, tuple[int, int] | None]:
        area = _weather_area(question)
        if area:
            city = _CITY_NAMES.get(area)
            if city:
                return area, _CITY_GRIDS[city]
            point = await self._kakao.geocode_region(area) if self._kakao.enabled else None
            return area, _grid(*point) if point else None
        entries = location if isinstance(location, list) else [location] if location else []
        for item in sorted(entries, key=lambda item: ("selected_region", "work_site", "current").index(item.source)):
            if item.source == "current" and not item.consent:
                continue
            if item.latitude is not None and item.longitude is not None:
                return coarse_region(item.address) or "선택한 위치", _grid(item.latitude, item.longitude)
            area = coarse_region(item.address)
            if area:
                return await self._locate(f"{area} 날씨", None)
        return None, None

    async def _rows(self, endpoint: str, release: datetime, grid: tuple[int, int]) -> list[dict]:
        assert self._http is not None and self._key is not None
        data = await provider_json(self._http, endpoint, {
            "serviceKey": unquote(self._key.get_secret_value()), "dataType": "JSON", "pageNo": 1, "numOfRows": 1000,
            "base_date": release.strftime("%Y%m%d"), "base_time": release.strftime("%H%M"), "nx": grid[0], "ny": grid[1],
        }, self._timeout, "kma")
        try:
            response = data["response"]
            code = str(response["header"]["resultCode"])
        except (KeyError, TypeError):
            raise ApiError(502, "kma_invalid_response", "기상청 데이터의 응답 형식을 확인할 수 없습니다.") from None
        if code == "03":
            return []
        if code not in {"00", "0"}:
            error = "kma_quota" if code == "22" else "kma_credentials" if code in {"20", "30", "31", "32"} else "kma_error"
            raise ApiError(503, error, "기상청 데이터 요청을 처리할 수 없습니다.")
        try:
            items = response["body"]["items"]["item"]
        except (KeyError, TypeError):
            items = None
        if not isinstance(items, list):
            raise ApiError(502, "kma_invalid_response", "기상청의 항목 형식을 확인할 수 없습니다.")
        day, hour = release.strftime("%Y%m%d"), release.strftime("%H%M")
        return [item for item in items if isinstance(item, dict) and item.get("baseDate") == day and item.get("baseTime") == hour]

    async def _observation(self, now: datetime, grid: tuple[int, int]) -> Observation | None:
        release = (now - timedelta(minutes=10)).replace(minute=0, second=0, microsecond=0)
        for _ in range(2):
            values = _values(await self._rows("getUltraSrtNcst", release, grid), release, observation=True)
            if values:
                observation = Observation(
                    observed_at=release, temperature_c=_decimal(values.get("T1H")),
                    humidity_percent=_percent(values.get("REH")), precipitation=_PRECIPITATION.get(_percent(values.get("PTY"))),
                )
                if any(value is not None for value in (observation.temperature_c, observation.humidity_percent, observation.precipitation)):
                    return observation
            release -= timedelta(hours=1)
        return None

    async def _forecast(self, now: datetime, day_offset: int, grid: tuple[int, int]) -> tuple:
        day = (now + timedelta(days=day_offset)).strftime("%Y%m%d")
        release = _forecast_release(now)
        rows = await self._rows("getVilageFcst", release, grid)
        windows: dict[datetime, dict[str, object]] = {}
        for row in rows:
            if row.get("fcstDate") != day or not isinstance(row.get("category"), str):
                continue
            try:
                valid = datetime.strptime(f"{day}{row['fcstTime']}", "%Y%m%d%H%M").replace(tzinfo=_KST)
            except (KeyError, ValueError):
                continue
            windows.setdefault(valid, {})[row["category"]] = row.get("fcstValue")
        forecast = []
        for valid, window in sorted(windows.items()):
            if valid < now.replace(minute=0, second=0, microsecond=0):
                continue
            values = {
                "temperature_c": _decimal(window.get("TMP")), "precipitation_probability_percent": _percent(window.get("POP")),
                "sky": _SKY.get(_percent(window.get("SKY"))), "precipitation": _PRECIPITATION.get(_percent(window.get("PTY"))),
            }
            if any(value is not None for value in values.values()):
                forecast.append(Forecast(valid_at=valid, **values))
                if len(forecast) == 4:
                    break

        low, high = self._range(rows, day)
        range_release = release
        range_error = None
        # An afternoon issue can omit the morning minimum. Use a single earlier issue for the daily range.
        morning = now.replace(hour=2, minute=0, second=0, microsecond=0)
        if (low is None or high is None) and release > morning and day_offset == 0:
            try:
                earlier = await self._rows("getVilageFcst", morning, grid)
                earlier_low, earlier_high = self._range(earlier, day)
                if earlier_low is not None and earlier_high is not None:
                    low, high, range_release = earlier_low, earlier_high, morning
            except ApiError as error:
                range_error = error.detail.code
        return (release if forecast else None, forecast, range_release if low is not None or high is not None else None,
                low, high, range_error)

    @staticmethod
    def _range(rows: list[dict], day: str) -> tuple[float | None, float | None]:
        values = {row["category"]: row.get("fcstValue") for row in rows
                  if row.get("fcstDate") == day and row.get("category") in ("TMN", "TMX")}
        return _decimal(values.get("TMN")), _decimal(values.get("TMX"))

    async def report(self, question: str, location: LocationInput | None, context: SystemContext) -> WeatherResult:
        if not self.enabled:
            return WeatherResult(status="unconfigured", errors=["kma_unconfigured"])
        try:
            area, grid = await self._locate(question, location)
        except ApiError as error:
            return WeatherResult(status="unavailable", errors=[error.detail.code])
        if grid is None:
            return WeatherResult(status="location_required", area=area)
        now = context.now.astimezone(_KST)
        plan = fresh_search(question, SystemContext(now))
        offset = (plan.day - now.date()).days if plan and plan.day else 0
        if not 0 <= offset <= 2:
            return WeatherResult(status="unavailable", area=area, errors=["kma_date_out_of_range"])
        observation, forecast = await asyncio.gather(
            self._observation(now, grid), self._forecast(now, offset, grid), return_exceptions=True,
        )
        result = WeatherResult(status="unavailable", area=area, forecast_date=(now + timedelta(days=offset)).date())
        if isinstance(observation, ApiError):
            result.errors.append(observation.detail.code)
        elif isinstance(observation, BaseException):
            raise observation
        else:
            result.observation = observation
        if isinstance(forecast, ApiError):
            result.errors.append(forecast.detail.code)
        elif isinstance(forecast, BaseException):
            raise forecast
        else:
            (result.forecast_issued_at, result.forecasts, result.temperature_range_issued_at,
             result.minimum_c, result.maximum_c, range_error) = forecast
            if range_error:
                result.errors.append(range_error)
        if result.observation or result.forecasts or result.temperature_range_issued_at:
            result.status = "success" if (result.observation and result.forecasts
                                          and result.minimum_c is not None and result.maximum_c is not None) else "partial"
        elif not result.errors:
            result.errors.append("kma_no_data")
        return result


def weather_answer(result: WeatherResult) -> str:
    if result.status == "location_required":
        return "날씨를 확인할 시·군·구나 지도에서 선택한 위치를 보내 주세요."
    if result.status == "unconfigured":
        return "기상청 관측·예보 조회가 아직 설정되지 않았습니다."
    if result.status == "unavailable":
        return "기상청의 관측·예보 데이터를 현재 확인할 수 없습니다."
    lines = [f"### {result.area or '선택한 지역'} 기상청 관측과 예보"]
    if observation := result.observation:
        fields = []
        if observation.temperature_c is not None:
            fields.append(f"기온 {observation.temperature_c:g}°C")
        if observation.humidity_percent is not None:
            fields.append(f"습도 {observation.humidity_percent}%")
        if observation.precipitation is not None:
            fields.append(f"강수 형태 {observation.precipitation}")
        lines.append(f"- 관측 {observation.observed_at:%m/%d %H:%M} KST · " + ", ".join(fields))
    if result.temperature_range_issued_at:
        values = []
        if result.minimum_c is not None:
            values.append(f"최저 {result.minimum_c:g}°C")
        if result.maximum_c is not None:
            values.append(f"최고 {result.maximum_c:g}°C")
        lines.append(f"- {result.forecast_date:%m/%d} 최저·최고 예보 ({result.temperature_range_issued_at:%m/%d %H:%M} KST 발표) · "
                     + ", ".join(values))
    if result.forecast_issued_at:
        lines.append(f"- 시간대별 예보 ({result.forecast_issued_at:%m/%d %H:%M} KST 발표)")
        for forecast in result.forecasts:
            details = [value for value in (forecast.sky, f"강수 {forecast.precipitation}" if forecast.precipitation else None) if value]
            if forecast.temperature_c is not None:
                details.append(f"{forecast.temperature_c:g}°C")
            if forecast.precipitation_probability_percent is not None:
                details.append(f"강수 확률 {forecast.precipitation_probability_percent}%")
            if details:
                lines.append(f"  - {forecast.valid_at:%m/%d %H:%M} · " + ", ".join(details))
    return "\n".join(lines)
