import asyncio
import re
from collections import OrderedDict
from collections.abc import Callable
from time import monotonic
from typing import Literal
from urllib.parse import unquote, urlsplit

import httpx

from app.config import Settings
from app.errors import ApiError
from app.fresh_search import TimeRange
from app.image_results import rank_images
from app.news_http import PublicNewsClient
from app.product_catalog import kinds_in
from app.product_merchants import MERCHANTS, PRODUCT_SCOPES
from app.schemas import ImageSearchResponse, SearchSource, WebSearchResponse
from app.search_query import validate_public_query
from app.search_results import authoritative_domain, clean_text, public_url, result_score, url_key
from app.tool_schema import SearchEngineFailure

_IMAGE_CACHE_SECONDS = 300
_IMAGE_CACHE_SIZE = 128
_PORTAL_HOSTS = {"naver.com", "daum.net", "google.com", "google.co.kr", "bing.com", "yahoo.com", "search.yahoo.com", "search.naver.com"}
_LANDING_PATH = re.compile(r"(?:/(?:home|index|main)(?:\.(?:html?|aspx?|jsp|php))?|/display/main(?:/[^/]+)?)/?$", re.I)
_QUERY_FILLER = {"검색", "찾기", "검색해", "찾아줘", "알려줘", "관련", "공식", "자료", "문서", "정보", "사용", "제품", "상품",
                 "규격", "추천", "가격", "방법", "온라인", "인터넷", "사이트", "구매", "판매", "뉴스", "대해", "현재", "최신"}


def _general_matchers(query: str) -> tuple[Callable[[SearchSource], bool], Callable[[SearchSource], bool]]:
    topics = kinds_in(query)
    words = {re.sub(r"(?<=\w{2})[을를은는이가의]$", "", word) for word in re.findall(r"[^\W_]{2,}", query.casefold())}
    words -= _QUERY_FILLER
    navigational = bool(re.search(r"홈페이지|공식\s*사이트", query))

    def accept(source: SearchSource) -> bool:
        parts = urlsplit(source.url)
        host = (parts.hostname or "").removeprefix("www.")
        if host in _PORTAL_HOSTS and parts.path in {"", "/"} and not parts.query:
            identity = f"{host} {source.title} {source.content}".casefold()
            return host in query.casefold() or (navigational and any(word in identity for word in words - {"홈페이지"}))
        landing = parts.path in {"", "/"} or _LANDING_PATH.search(parts.path)
        if topics and landing and not parts.query and not navigational:
            return False
        evidence = f"{source.title} {source.content} {unquote(parts.path)}"
        return not topics or any(topic.aliases.search(evidence) for topic in topics)

    def prefer(source: SearchSource) -> bool:
        title = source.title.casefold()
        return (any(topic.aliases.search(title) for topic in topics)
                or bool(words) and sum(word in title for word in words) >= min(2, len(words)))

    return accept, prefer


def _rank_results(
    results: list[object], limit: int, accept_source: Callable[[SearchSource], bool] | None,
    prefer_source: Callable[[SearchSource], bool] | None,
) -> tuple[list[SearchSource], bool]:
    candidates = []
    for index, item in enumerate(results):
        if not isinstance(item, dict):
            continue
        url = public_url(item.get("url"))
        title = clean_text(item.get("title"), 220)
        if not url or not title:
            continue
        key = url_key(url)
        host = key[0]
        score = result_score(item.get("score"))
        relevance = score if score is not None and score > 0 else 1 / (index + 1)
        if authoritative_domain(host):
            relevance *= 1.5
        source = SearchSource(
            id=1,
            title=title,
            content=clean_text(item.get("content"), 1000),
            url=url,
            engine=clean_text(item.get("engine"), 80) or None,
            score=score,
            published_date=clean_text(item.get("publishedDate"), 80) or None,
            thumbnail=public_url(item.get("thumbnail")),
        )
        candidates.append((relevance, key, source))

    sources = []
    seen = set()
    def priority(candidate: tuple) -> tuple[bool, float]:
        relevance, _, source = candidate
        return bool(prefer_source and prefer_source(source)), relevance

    for _, key, source in sorted(candidates, key=priority, reverse=True):
        if key in seen or (accept_source is not None and not accept_source(source)):
            continue
        seen.add(key)
        sources.append(source.model_copy(update={"id": len(sources) + 1}))
        if len(sources) == limit:
            break
    return sources, bool(candidates)


def _search_results(data: object) -> tuple[list[object], list[str], bool]:
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ApiError(502, "searxng_invalid_response", "SearXNG 검색 응답 형식이 올바르지 않습니다.")
    failures = data.get("unresponsive_engines")
    if failures is None:
        failures = []
    if not isinstance(failures, list):
        raise ApiError(502, "searxng_invalid_response", "SearXNG 검색 엔진 상태 형식이 올바르지 않습니다.")

    failed_engines = []
    for failure in failures:
        engine = clean_text(failure[0] if isinstance(failure, list) and failure else failure, 80)
        if engine and engine not in failed_engines:
            failed_engines.append(engine)
    return data["results"], failed_engines, bool(failures)


def _engine_details(data: dict) -> list[SearchEngineFailure]:
    details = []
    patterns = (
        ("captcha", r"captcha|challenge"), ("rate_limited", r"rate limit|too many requests?|\b429\b"),
        ("access_denied", r"access denied|forbidden|\b40[13]\b"), ("timeout", r"time[ -]?out|timed out"),
        ("parsing_error", r"pars(?:e|ing)|decode|json"), ("http_error", r"http|\b[45]\d\d\b"),
        ("unavailable", r"no engine|unavailable|disabled|not supported|connection"),
    )
    for entry in data.get("unresponsive_engines") or []:
        raw_engine, raw_reason = (entry + [""])[:2] if isinstance(entry, list) and entry else (entry, "")
        engine = clean_text(raw_engine, 80)
        if not engine:
            continue
        reason = clean_text(raw_reason, 150).casefold()
        status = re.search(r"\b[45]\d\d\b", reason)
        details.append(SearchEngineFailure(
            engine=engine, reason=next((code for code, pattern in patterns if re.search(pattern, reason)), "unknown"),
            suspended=reason.startswith("suspended"), http_status=int(status[0]) if status else None,
        ))
    return details


def _parse_results(
    query: str, data: object, limit: int, accept_source: Callable[[SearchSource], bool] | None,
    *, keep_engine_failures: bool = False, prefer_source: Callable[[SearchSource], bool] | None = None,
) -> WebSearchResponse:
    results, failed_engines, has_failures = _search_results(data)
    sources, has_candidates = _rank_results(results, limit, accept_source, prefer_source)
    if not has_candidates and has_failures and not keep_engine_failures:
        raise ApiError(502, "searxng_engines_failed", "일부 검색 엔진에 오류가 발생했고 사용할 결과가 없습니다.")
    if not has_candidates and results:
        raise ApiError(502, "searxng_invalid_response", "SearXNG 결과에서 유효한 출처를 찾을 수 없습니다.")
    response = WebSearchResponse(
        query=query,
        status=("partial" if has_failures else "success") if sources else "no_results",
        results=sources,
        failed_engines=failed_engines,
    )
    response._engine_failures = _engine_details(data)
    return response


class SearXNGClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._http = None
        self.public_news = PublicNewsClient(settings.provider_timeout)
        self._image_slots = asyncio.Semaphore(2)
        self._image_cache: OrderedDict[str, tuple[float, ImageSearchResponse]] = OrderedDict()
        self._image_pending: dict[str, asyncio.Task[ImageSearchResponse]] = {}
        self._image_engine_config: tuple[float, frozenset[str]] = (0, frozenset())
        self._image_config_lock = asyncio.Lock()
        if settings.searxng_base_url is not None and (
            settings.web_search_enabled or settings.image_search_enabled or settings.product_search_enabled
        ):
            self._http = httpx.AsyncClient(
                base_url=str(settings.searxng_base_url),
                timeout=settings.searxng_timeout,
                trust_env=False,
                follow_redirects=False,
            )

    @property
    def enabled(self) -> bool:
        return self.settings.web_search_enabled and self._http is not None

    @property
    def image_enabled(self) -> bool:
        return self.settings.image_search_enabled and self._http is not None

    async def aclose(self) -> None:
        pending = list(self._image_pending.values())
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if self._http is not None:
            await self._http.aclose()

    async def search(
        self, query: str, *, time_range: TimeRange | None = None, category: Literal["general", "news", "news,general"] = "general",
        accept_source: Callable[[SearchSource], bool] | None = None,
        keep_engine_failures: bool = False, prefer_source: Callable[[SearchSource], bool] | None = None,
        result_limit: int | None = None,
    ) -> WebSearchResponse:
        if not self.enabled:
            raise ApiError(503, "web_search_disabled", "웹 검색이 비활성화되어 있습니다.")
        query = validate_public_query(query)
        data = await self._request(query, category, self.settings.searxng_timeout, time_range=time_range)
        if category == "general" and accept_source is None:
            accept_source, prefer_topic = _general_matchers(query)
            prefer_source = prefer_source or prefer_topic
        return _parse_results(query, data, min(40, result_limit or self.settings.searxng_max_results), accept_source,
                              keep_engine_failures=keep_engine_failures, prefer_source=prefer_source)

    @property
    def product_enabled(self) -> bool:
        return self.settings.product_search_enabled and self._http is not None

    async def product_hits(
        self, query: str, timeout: float, *, scope: str | None = None, engines: tuple[str, ...] = (),
    ) -> tuple[list[object], list[str], list[SearchEngineFailure]]:
        if not self.product_enabled:
            raise ApiError(503, "product_search_disabled", "상품 검색이 비활성화되어 있습니다.")
        query = validate_public_query(query)
        if scope is not None:
            if scope not in PRODUCT_SCOPES and not any(scope in merchant.domains for merchant in MERCHANTS.values()):
                raise ValueError("Unknown product search domain")
            query = f"{query} site:{scope}"
        data = await self._request(query, "general", timeout, engines=engines)
        hits, failed, _ = _search_results(data)
        return hits, failed, _engine_details(data)

    async def search_images(self, query: str, limit: int | None = None) -> ImageSearchResponse:
        if not self.image_enabled:
            raise ApiError(503, "image_search_disabled", "이미지 검색이 비활성화되어 있습니다.")
        query = validate_public_query(query)
        limit = min(limit or self.settings.image_search_max_results, self.settings.image_search_max_total)
        saved = self._image_cache.get(query)
        if saved and saved[0] > monotonic():
            self._image_cache.move_to_end(query)
            return saved[1].model_copy(update={"results": saved[1].results[:limit], "cached": True})
        self._image_cache.pop(query, None)
        task = self._image_pending.get(query)
        if task is None:
            task = asyncio.create_task(self._fetch_images(query))
            self._image_pending[query] = task
            task.add_done_callback(lambda completed: self._finish_image_lookup(query, completed))
        response = await asyncio.shield(task)
        return response.model_copy(update={"results": response.results[:limit]})

    def _finish_image_lookup(self, query: str, task: asyncio.Task[ImageSearchResponse]) -> None:
        self._image_pending.pop(query, None)
        if task.cancelled() or task.exception() is not None:
            return
        response = task.result()
        if response.status != "partial":
            self._image_cache[query] = (monotonic() + _IMAGE_CACHE_SECONDS, response)
            if len(self._image_cache) > _IMAGE_CACHE_SIZE:
                self._image_cache.popitem(last=False)

    async def _fetch_images(self, query: str) -> ImageSearchResponse:
        results, failed_engines, has_failures = await self.image_hits(query, self.settings.image_search_timeout)
        images = rank_images(results, query, self.settings.image_search_max_total)
        if not images and has_failures and not results:
            raise ApiError(502, "searxng_engines_failed", "검색 엔진 오류로 사용할 이미지가 없습니다.")
        return ImageSearchResponse(
            query=query, status="partial" if has_failures else "success" if images else "no_results",
            results=images, failed_engines=failed_engines,
        )

    async def enabled_image_engines(self, preferred: tuple[str, ...]) -> tuple[str, ...]:
        if not self.image_enabled or self._http is None:
            return ()
        async with self._image_config_lock:
            expires, enabled = self._image_engine_config
            if expires <= monotonic():
                try:
                    async with asyncio.timeout(.4):
                        response = await self._http.get("config", timeout=.4)
                        response.raise_for_status()
                        data = response.json()
                except (TimeoutError, httpx.HTTPError, ValueError):
                    data = None
                rows = data.get("engines") if isinstance(data, dict) else None
                enabled = frozenset(row["name"] for row in rows
                                    if isinstance(row, dict) and isinstance(row.get("name"), str)
                                    and row.get("enabled") is True and isinstance(row.get("categories"), list)
                                    and "images" in row["categories"]) if isinstance(rows, list) else frozenset()
                self._image_engine_config = (monotonic() + (300 if enabled else 30), enabled)
        return tuple(name for name in preferred if name in enabled)

    async def image_hits(
        self, query: str, timeout: float, *, engines: tuple[str, ...] = (),
    ) -> tuple[list[object], list[str], bool]:
        if not self.image_enabled:
            raise ApiError(503, "image_search_disabled", "이미지 검색이 비활성화되어 있습니다.")
        query = validate_public_query(query)
        try:
            async with asyncio.timeout(timeout):
                async with self._image_slots:
                    data = await self._request(query, "images", timeout, engines=engines)
        except TimeoutError as exc:
            raise ApiError(504, "searxng_timeout", "이미지 검색 응답 대기 시간이 초과됐습니다.") from exc
        return _search_results(data)

    async def _request(
        self, query: str, category: str, timeout: float, *, time_range: TimeRange | None = None,
        engines: tuple[str, ...] = (),
    ) -> object:
        assert self._http is not None
        label = "이미지 검색" if category == "images" else "웹 검색"
        params: dict[str, str | int] = {
            "q": query,
            "format": "json",
            "language": self.settings.searxng_language,
            "safesearch": 2,
        }
        # SearXNG adds engines from categories to an explicit list if both
        # parameters are present. Product scope probes need the list alone.
        if engines:
            params["engines"] = ",".join(engines)
        else:
            params["categories"] = category
        if time_range is not None:
            params["time_range"] = time_range
        try:
            async with asyncio.timeout(timeout):
                response = await self._http.get("search", params=params, timeout=timeout)
            response.raise_for_status()
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ApiError(504, "searxng_timeout", f"{label} 응답 대기 시간이 초과됐습니다.") from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in {429, 503}:
                raise ApiError(503, "searxng_unavailable", f"{label}을 일시적으로 사용할 수 없습니다.") from exc
            raise ApiError(502, "searxng_error", f"SearXNG가 HTTP {status} 응답을 반환했습니다.") from exc
        except httpx.RequestError as exc:
            raise ApiError(503, "searxng_unavailable", "SearXNG 서버에 연결할 수 없습니다.") from exc

        try:
            return response.json()
        except ValueError as exc:
            raise ApiError(502, "searxng_invalid_response", "SearXNG가 JSON 검색 결과를 반환하지 않았습니다.") from exc
