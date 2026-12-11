import asyncio
import re
from collections import OrderedDict, deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from time import monotonic
from typing import Literal
from urllib.parse import unquote
from xml.etree import ElementTree

import httpx

from app.config import Settings
from app.errors import ApiError
from app.provider_http import check_provider_status, provider_response
from app.tool_schema import WeatherIssue
from app.weather_dates import KST
from app.weather_regions import Grid

ShortEndpoint = Literal["getUltraSrtNcst", "getUltraSrtFcst", "getVilageFcst"]
MidEndpoint = Literal["getMidFcst", "getMidLandFcst", "getMidTa"]
Endpoint = ShortEndpoint | MidEndpoint
Selector = Grid | str | int
CacheKey = tuple[Endpoint, datetime, Selector]
_SHORT_PATH = "VilageFcstInfoService_2.0"
_MID_PATH = "MidFcstInfoService"
_TTL = {"getUltraSrtNcst": 300, "getUltraSrtFcst": 600, "getVilageFcst": 10800,
        "getMidFcst": 86400, "getMidLandFcst": 86400, "getMidTa": 86400}
_PAGE_SIZE = 1000
_MAX_PAGES = 3
_MAX_CACHE_ENTRIES = 512
_MAX_PENDING = 32
_MAX_CALLS_PER_MINUTE = 60
_MAX_CALLS_PER_SERVICE_PER_DAY = 10_000
_RESULT_CODES = {
    "01": "kma_provider_application", "02": "kma_provider_database", "03": "kma_no_data", "04": "kma_provider_http",
    "05": "kma_timeout", "10": "kma_invalid_request", "11": "kma_invalid_request", "12": "kma_service_unavailable",
    "20": "kma_credentials", "21": "kma_credentials", "22": "kma_quota", "30": "kma_credentials",
    "31": "kma_credentials", "32": "kma_credentials", "33": "kma_credentials", "99": "kma_error",
}
_INVALID_RESPONSE = "kma_invalid_response"
_AUTH_CATEGORY = {"20": "access_denied", "21": "key_suspended", "30": "invalid_key",
                  "31": "key_expired", "32": "source_ip_denied", "33": "unsigned_request"}
_CACHE_STATS: ContextVar[dict[str, int] | None] = ContextVar("kma_cache_stats", default=None)

WeatherRows = tuple[dict, ...]
WeatherPayload = tuple[WeatherRows, WeatherIssue | None]


def _cache_stat(name: str) -> None:
    if (counts := _CACHE_STATS.get()) is not None:
        counts[name] = counts.get(name, 0) + 1


def _provider_code(value: object) -> str | None:
    if isinstance(value, (str, int)) and not isinstance(value, bool) and re.fullmatch(r"[0-9]{1,2}", str(value).strip()):
        return str(value).strip().zfill(2)
    return None


def _envelope(response: httpx.Response) -> tuple[str | None, dict]:
    try:
        payload = response.json()
    except (ValueError, RecursionError):
        content = response.content
        if len(content) <= 16384 and b"<!" not in content:
            try:
                root = ElementTree.fromstring(content)
                return _provider_code(root.findtext(".//returnReasonCode") or root.findtext(".//resultCode")), {}
            except ElementTree.ParseError:
                pass
        return None, {}
    if not isinstance(payload, dict):
        return None, {}
    envelope = payload.get("response", payload.get("OpenAPI_ServiceResponse", payload))
    if not isinstance(envelope, dict):
        return None, {}
    header = envelope.get("header", envelope.get("cmmMsgHeader", {}))
    if not isinstance(header, dict):
        return None, {}
    code = _provider_code(header.get("resultCode", header.get("returnReasonCode")))
    body = envelope.get("body")
    return code, body if isinstance(body, dict) else {}


def _items(body: dict) -> tuple[WeatherRows, int | None] | None:
    total = body.get("totalCount")
    count = int(total) if isinstance(total, (str, int)) and re.fullmatch(r"\d{1,8}", str(total)) else None
    items = body.get("items")
    if count == 0 and (not items or (isinstance(items, dict) and not items.get("item"))):
        return (), count
    rows = items.get("item") if isinstance(items, dict) else None
    if isinstance(rows, dict):
        return (rows,), count
    if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
        return tuple(rows), count
    return None


class KMAProvider:
    def __init__(self, settings: Settings) -> None:
        self._key = settings.kma_service_key
        self._timeout = settings.provider_timeout
        self._http = httpx.AsyncClient(
            base_url="https://apis.data.go.kr/1360000/", follow_redirects=False, trust_env=False, timeout=self._timeout,
        ) if self._key is not None else None
        self._cache: OrderedDict[CacheKey, tuple[float, WeatherPayload]] = OrderedDict()
        self._pending: dict[CacheKey, asyncio.Task[WeatherPayload]] = {}
        self._upstream_calls: deque[float] = deque()
        self._quota_day = None
        self._daily_calls = {_SHORT_PATH: 0, _MID_PATH: 0}
        self._slots = asyncio.Semaphore(4)

    @property
    def enabled(self) -> bool:
        return self._http is not None

    @staticmethod
    @contextmanager
    def measure_cache() -> Iterator[dict[str, int]]:
        counts: dict[str, int] = {}
        token = _CACHE_STATS.set(counts)
        try:
            yield counts
        finally:
            _CACHE_STATS.reset(token)

    async def aclose(self) -> None:
        pending = tuple(self._pending.values())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if self._http is not None:
            await self._http.aclose()

    async def short(self, endpoint: ShortEndpoint, release: datetime, grid: Grid) -> WeatherPayload:
        return await self._request(endpoint, release, grid)

    async def mid(self, endpoint: MidEndpoint, release: datetime, selector: str | int) -> WeatherPayload:
        return await self._request(endpoint, release, selector)

    def cached_previous_mid(self, endpoint: MidEndpoint, release: datetime, selector: str | int) -> WeatherPayload | None:
        entry = self._cache.get((endpoint, release, selector))
        if entry and entry[0] + 900 > monotonic() and entry[1][0] and not entry[1][1]:
            _cache_stat("previous_release")
            return entry[1]
        return None

    async def _request(self, endpoint: Endpoint, release: datetime, selector: Selector) -> WeatherPayload:
        key = (endpoint, release, selector)
        if entry := self._cache.get(key):
            if entry[0] > monotonic():
                self._cache.move_to_end(key)
                _cache_stat("hits")
                return entry[1]
            del self._cache[key]
        task = self._pending.get(key)
        if task is None:
            if len(self._pending) >= _MAX_PENDING:
                return (), WeatherIssue(endpoint=endpoint, code="kma_local_rate_limited")
            _cache_stat("misses")
            task = asyncio.create_task(self._fill(key))
            self._pending[key] = task
            task.add_done_callback(_observe_result)
        else:
            _cache_stat("shared")
        return await asyncio.shield(task)

    async def _fill(self, key: CacheKey) -> WeatherPayload:
        try:
            result = await self._fetch(*key)
            rows, issue = result
            ttl = _TTL[key[0]] if rows and not issue else 30
            self._cache[key] = (monotonic() + ttl, result)
            if len(self._cache) > _MAX_CACHE_ENTRIES:
                self._cache.popitem(last=False)
            return result
        finally:
            self._pending.pop(key, None)

    async def _fetch(self, endpoint: Endpoint, release: datetime, selector: Selector) -> WeatherPayload:
        if self._http is None or self._key is None:
            return (), WeatherIssue(endpoint=endpoint, code="kma_unconfigured")
        key = unquote(self._key.get_secret_value())
        if not key or "%" in key or any(char.isspace() for char in key):
            return (), WeatherIssue(endpoint=endpoint, code="kma_key_encoding")
        params: dict[str, str | int] = {
            "serviceKey": key, "dataType": "JSON", "numOfRows": _PAGE_SIZE,
        }
        if isinstance(selector, tuple):
            service = _SHORT_PATH
            params.update(base_date=release.strftime("%Y%m%d"), base_time=release.strftime("%H%M"), nx=selector[0], ny=selector[1])
        else:
            service = _MID_PATH
            params.update({"tmFc": release.strftime("%Y%m%d%H%M"),
                           "stnId" if endpoint == "getMidFcst" else "regId": selector})

        result: list[dict] = []
        for page in range(1, _MAX_PAGES + 1):
            params["pageNo"] = page
            response = None
            try:
                async with self._slots:
                    now = monotonic()
                    day = datetime.now(KST).date()
                    while self._upstream_calls and self._upstream_calls[0] <= now - 60:
                        self._upstream_calls.popleft()
                    if day != self._quota_day:
                        self._quota_day = day
                        self._daily_calls = {_SHORT_PATH: 0, _MID_PATH: 0}
                    if len(self._upstream_calls) >= _MAX_CALLS_PER_MINUTE or self._daily_calls[service] >= _MAX_CALLS_PER_SERVICE_PER_DAY:
                        return tuple(result), WeatherIssue(endpoint=endpoint, code="kma_local_rate_limited")
                    self._upstream_calls.append(now)
                    self._daily_calls[service] += 1
                    response = await provider_response(self._http, f"{service}/{endpoint}", params, self._timeout, "kma")
                code, body = _envelope(response)
                if code and code != "00":
                    return tuple(result), WeatherIssue(endpoint=endpoint, code=_RESULT_CODES.get(code, "kma_error"),
                                                       provider_code=code, http_status=response.status_code,
                                                       category=_AUTH_CATEGORY.get(code))
                check_provider_status(response, "kma")
            except ApiError as error:
                return tuple(result), WeatherIssue(endpoint=endpoint, code=error.detail.code,
                                                   http_status=response.status_code if response is not None else None,
                                                   category="access_denied" if response is not None and response.status_code == 403 else None)
            parsed = _items(body) if code == "00" else None
            if parsed is None:
                return tuple(result), WeatherIssue(endpoint=endpoint, code=_INVALID_RESPONSE, http_status=response.status_code)
            rows, total = parsed
            result.extend(rows)
            if total is None or len(result) >= total:
                return tuple(result), None
            if not rows:
                break
        return tuple(result), WeatherIssue(endpoint=endpoint, code="kma_incomplete_response")


def _observe_result(task: asyncio.Task[WeatherPayload]) -> None:
    # An HTTP client may disconnect while the shared provider request is still running.
    if not task.cancelled():
        task.exception()
