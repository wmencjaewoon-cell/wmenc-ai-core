import asyncio
import json
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from typing import Literal, Protocol

from app.config import Settings
from app.errors import ApiError
from app.ollama import OllamaClient
from app.product_catalog import (
    RETAIL_TRADES, ProductCriteria, direct_criteria, online_purchase_requested, product_kind, purchase_is_local, wants_purchase,
)
from app.product_merchants import MAIN_MARKETPLACES, MERCHANTS, merchant_search_url
from app.product_results import order_products, product_key, rank_products
from app.product_schema import (
    MerchantSearchLink, ProductGroup, ProductResult, ProductSearchAttempt, ProductSearchMetadata, ProductSearchResponse,
    ProductStatus,
)
from app.repair_safety import detect_hazards
from app.repair_schema import RepairItem, RepairResult
from app.schemas import ChatRequest
from app.search_query import check_search_privacy, local_only
from app.searxng import SearXNGClient

_ERROR_STATUS: dict[int, ProductStatus] = {400: "blocked", 503: "unavailable", 504: "timeout"}
_ADDITIONAL_STORES = 2
_MARKET_DETAIL_MINIMUM = 2


def _index_unavailable(attempt: ProductSearchAttempt) -> bool:
    if attempt.error_code:
        return True
    severe = {"captcha", "rate_limited", "access_denied", "timeout", "unavailable", "http_error"}
    return attempt.provider_candidates == 0 and len({issue.engine for issue in attempt.engine_failures
                                                      if issue.suspended or issue.reason in severe}) >= 2


class ProductProvider(Protocol):
    @property
    def enabled(self) -> bool: ...

    async def find(self, request: ProductCriteria, timeout: float, *, expand: bool) -> ProductSearchResponse: ...


class SearXNGProductProvider:
    def __init__(self, client: SearXNGClient) -> None:
        self._client = client

    @property
    def enabled(self) -> bool:
        return self._client.product_enabled

    async def find(self, request: ProductCriteria, timeout: float, *, expand: bool) -> ProductSearchResponse:
        query = request.query
        attempts = []
        results = []
        attempted_stores = []
        deadline = monotonic() + timeout

        async def lookup(merchant: str | None = None, scope: str | None = None, *, terms: str | None = None) -> None:
            lookup_query = terms or query
            effective_query = f"{lookup_query} site:{scope}" if scope else lookup_query
            remaining = deadline - monotonic() - min(.08, timeout / 5)
            budget = max(.01, min(remaining, timeout * .25 if attempts else timeout))
            try:
                hits, failed, failures = await self._client.product_hits(lookup_query, budget, scope=scope)
            except ApiError as exc:
                attempts.append(ProductSearchAttempt(query=effective_query, merchant_id=merchant, scope=scope,
                                                     status=_ERROR_STATUS.get(exc.status_code, "error"), error_code=exc.detail.code))
                return
            candidates = rank_products(hits, request)
            if merchant:
                candidates = [item for item in candidates if item.merchant_id == merchant]
            details = sum(item.product_url is not None for item in candidates)
            status = ("partial" if candidates else "error") if failed else ("success" if candidates else "no_results")
            attempts.append(ProductSearchAttempt(query=effective_query, merchant_id=merchant, scope=scope, status=status,
                                                 provider_candidates=len(hits), results=len(candidates), detail_pages=details,
                                                 failed_engines=failed, engine_failures=failures))
            results.extend(candidates)

        if request.merchant:
            attempted_stores.append(request.merchant)
            merchant = MERCHANTS[request.merchant]
            scopes = ("smartstore.naver.com", "search.shopping.naver.com") if request.merchant == "naver" else merchant.domains[:1]
            for scope in scopes:
                await lookup(request.merchant, scope)
                if attempts[-1].detail_pages or _index_unavailable(attempts[-1]):
                    break
            if (len(scopes) == 1 and request.specs and attempts[0].detail_pages == 0 and not _index_unavailable(attempts[0])
                    and monotonic() < deadline - min(.16, timeout / 3)):
                broader = ProductCriteria(request.kind, request.brand).query
                await lookup(request.merchant, scopes[0], terms=broader)
        else:
            await lookup()
            venues = {item.merchant_id or item.merchant for item in results if item.product_url}
            market_venues = set(MAIN_MARKETPLACES) & venues
            if expand and (
                len(venues) < 3 or len(market_venues) < _MARKET_DETAIL_MINIMUM
            ):
                fallbacks = [key for key in MAIN_MARKETPLACES if key not in market_venues][:_ADDITIONAL_STORES]
                attempted_stores.extend(fallbacks)
                for key in fallbacks:
                    if _index_unavailable(attempts[-1]) or monotonic() >= deadline - min(.16, timeout / 3):
                        break
                    await lookup(key, MERCHANTS[key].domains[0])

        ordered = order_products(results, request.price_order)
        stores_with_details = {item.merchant_id for item in ordered if item.product_url is not None}
        links = [MerchantSearchLink(merchant_id=key, merchant=MERCHANTS[key].name, url=url)
                 for key in attempted_stores if key not in stores_with_details
                 if (url := merchant_search_url(key, request.terms)) is not None]
        failed_engines = list(dict.fromkeys(engine for attempt in attempts for engine in attempt.failed_engines))
        errors = {attempt.status for attempt in attempts} - {"success", "no_results"}
        if ordered:
            status = "partial" if errors else "success"
        else:
            status = next((value for value in ("timeout", "unavailable", "error", "blocked") if value in errors), "no_results")
        return ProductSearchResponse(query=query, status=status, results=ordered, failed_engines=failed_engines,
                                     attempts=attempts, merchant_search_links=links)


@dataclass(slots=True)
class ProductTarget:
    request: ProductCriteria
    item: RepairItem | None = None
    category: Literal["query", "tool", "part"] = "query"
    expand: bool = False

    @property
    def query(self) -> str:
        return self.request.query

    @property
    def cache_key(self) -> tuple[str, str | None, bool, bool]:
        return self.query, self.request.merchant, self.request.price_order, self.expand


async def classify_retail_trades(ollama: OllamaClient, item: str) -> tuple[str, ...]:
    options = ", ".join(f"{key}={trade.label}" for key, trade in RETAIL_TRADES.items())
    schema = {"type": "array", "items": {"type": "string", "enum": list(RETAIL_TRADES)}, "maxItems": 4}
    try:
        async with asyncio.timeout(8):
            response = await ollama.structured(
                ChatRequest(messages=[{"role": "user", "content": item}]),
                system_prompt=f"상품명에 맞는 국내 오프라인 판매 업종을 관련성순으로 고르세요. "
                f"허용 목록에서만 선택하고 업체명·재고는 답하지 마세요. 근거가 없으면 빈 배열입니다. {options}",
                output_format=schema, num_predict=64, think=False,
            )
        values = json.loads(response.message.content)
    except (ApiError, TimeoutError, ValueError):
        return ()
    if not isinstance(values, list) or len(values) > 4 or any(not isinstance(value, str) or value not in RETAIL_TRADES for value in values):
        return ()
    return tuple(dict.fromkeys(values))


class ProductSearchService:
    def __init__(self, settings: Settings, provider: ProductProvider) -> None:
        self.settings = settings
        self._provider = provider
        self._slots = asyncio.Semaphore(2)
        self._cache: OrderedDict[tuple[str, str | None, bool, bool], tuple[float, ProductSearchResponse]] = OrderedDict()
        self._pending: dict[tuple[str, str | None, bool, bool], asyncio.Task[ProductSearchResponse]] = {}

    @property
    def enabled(self) -> bool:
        return self.settings.product_search_enabled and self._provider.enabled

    async def aclose(self) -> None:
        tasks = list(self._pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _find(self, target: ProductTarget) -> ProductSearchResponse:
        timeout = self.settings.product_search_timeout
        try:
            async with asyncio.timeout(timeout):
                async with self._slots:
                    return await self._provider.find(target.request, timeout, expand=target.expand)
        except TimeoutError:
            return ProductSearchResponse(query=target.query, status="timeout")
        except ApiError as exc:
            code = exc.detail.code
            status = "disabled" if code == "product_search_disabled" else _ERROR_STATUS.get(exc.status_code, "error")
            return ProductSearchResponse(query=target.query, status=status)

    def _record(self, key: tuple[str, str | None, bool, bool], task: asyncio.Task[ProductSearchResponse]) -> None:
        self._pending.pop(key, None)
        if task.cancelled() or task.exception() is not None:
            return
        result = task.result()
        if result.status not in {"success", "no_results", "partial"}:
            return
        ttl = 300 if result.status == "success" else 90 if result.results else 45
        self._cache[key] = monotonic() + ttl, result
        if len(self._cache) > 128:
            self._cache.popitem(last=False)

    async def _lookup(self, target: ProductTarget) -> ProductSearchResponse:
        key = target.cache_key
        cached = self._cache.get(key)
        if cached and cached[0] > monotonic():
            self._cache.move_to_end(key)
            return cached[1].model_copy(update={"cached": True})
        self._cache.pop(key, None)
        task = self._pending.get(key)
        if task is None:
            task = asyncio.create_task(self._find(target))
            self._pending[key] = task
            task.add_done_callback(lambda done: self._record(key, done))
        return await asyncio.shield(task)

    async def _batch(self, targets: list[ProductTarget]) -> dict[str, ProductSearchResponse]:
        selected = {target.query: target for target in targets}
        queries = list(selected)[:self.settings.product_search_max_queries]
        tasks = {query: asyncio.create_task(self._lookup(selected[query])) for query in queries}
        if not tasks:
            return {}
        try:
            await asyncio.wait(tasks.values(), timeout=self.settings.product_search_timeout)
            return {
                query: task.result() if task.done() else ProductSearchResponse(query=query, status="timeout")
                for query, task in tasks.items()
            }
        finally:
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)

    async def search_direct(self, text: str, limit: int | None) -> ProductSearchResponse:
        query, terms = direct_criteria(text)
        if detect_hazards(query):
            raise ApiError(400, "product_search_restricted", "위험한 작업은 점검 범위를 확인하는 것이 우선입니다.")
        if not self.enabled:
            raise ApiError(503, "product_search_disabled", "상품 검색이 비활성화되어 있습니다.")
        if not terms:
            raise ApiError(400, "invalid_product_query", "온라인에서 찾을 공구나 부품의 이름을 입력해 주세요.")
        targets = [ProductTarget(criteria, expand=index == 0) for index, criteria in enumerate(terms)]
        results = await self._batch(targets)
        maximum = min(limit or self.settings.product_search_max_results, self.settings.product_search_max_total)
        metadata = self._collect(targets, results, maximum, per_query=maximum)
        return ProductSearchResponse(
            query=query, status=metadata.product_search_status, results=metadata.products,
            failed_engines=list(dict.fromkeys(engine for result in results.values() for engine in result.failed_engines)),
            cached=bool(results) and all(result.cached for result in results.values()),
            attempts=metadata.product_attempts, merchant_search_links=metadata.merchant_search_links,
        )

    async def for_chat(
        self, mode: str, text: str, *, history: list[str], report: RepairResult | None = None, nearby: bool = False,
        criteria: ProductCriteria | None = None,
    ) -> ProductSearchMetadata:
        online = online_purchase_requested(text)
        if mode == "off" or local_only(text) or purchase_is_local(text) or (nearby and not online):
            return ProductSearchMetadata()
        if report is not None and (
            report.recommended_action != "self_repair" or report.risk_level != "low" or report.hazards or not report.repair_steps
        ):
            return ProductSearchMetadata(product_search_status="blocked" if mode == "on" or wants_purchase(text) else "skipped")
        if detect_hazards(text):
            return ProductSearchMetadata(product_search_status="blocked" if mode == "on" or wants_purchase(text) else "skipped")
        if mode == "auto" and report is None and criteria is None and not wants_purchase(text):
            return ProductSearchMetadata()
        if not self.enabled:
            return ProductSearchMetadata(product_search_status="disabled")
        try:
            for turn in history:
                check_search_privacy(turn)
            if report is None:
                terms = [criteria] if criteria else direct_criteria(text)[1]
                targets = [ProductTarget(choice, expand=index == 0 and (criteria is not None or wants_purchase(text)))
                           for index, choice in enumerate(terms)]
            else:
                targets = self._repair_targets(report, text, explicit=online)
        except ApiError as exc:
            return ProductSearchMetadata(product_search_status="blocked" if exc.detail.code == "web_search_blocked" else "no_query")
        if not targets:
            return ProductSearchMetadata(product_search_status="no_query")
        results = await self._batch(targets)
        return self._collect(targets, results, self.settings.product_search_max_total)

    @staticmethod
    def _repair_targets(report: RepairResult, text: str, *, explicit: bool) -> list[ProductTarget]:
        requested = {criteria.kind.name: criteria for criteria in direct_criteria(text)[1]} if explicit else {}
        targets = []
        for category, items in (("part", report.parts), ("tool", report.tools)):
            for item in items:
                kind = product_kind(item.name, report.issue_area)
                if kind is None or (requested and kind.name not in requested):
                    continue
                if item.purchase_condition and not kind.aliases.search(text):
                    continue
                targets.append(ProductTarget(requested.get(kind.name) or ProductCriteria(kind), item, category,
                                             expand=explicit and not targets))
        return targets

    def _collect(
        self, targets: list[ProductTarget], results: dict[str, ProductSearchResponse], maximum: int, *, per_query: int | None = None,
    ) -> ProductSearchMetadata:
        products: list[ProductResult] = []
        groups: list[ProductGroup] = []
        known = {}
        limit = per_query or self.settings.product_search_max_results
        ordered = [(query, results[query].results[:limit]) for query in results]
        ids = {query: [] for query in results}
        # Allocate one result per search before assigning additional results.
        for index in range(limit):
            for query, candidates in ordered:
                if index >= len(candidates):
                    continue
                product = candidates[index]
                key = product_key(product)
                if key not in known and len(products) < maximum:
                    known[key] = len(products) + 1
                    products.append(product.model_copy(update={"id": known[key]}))
                if key in known:
                    ids[query].append(known[key])
        for target in targets:
            if target.query not in ids or not ids[target.query]:
                continue
            matches = ids[target.query]
            if target.item is not None:
                target.item.product_ids = matches
            groups.append(ProductGroup(
                type=target.category, item_id=target.item.id if target.item else None,
                name=target.item.name if target.item else target.request.kind.name, query=target.query,
                product_ids=matches, compatibility_note=target.request.kind.compatibility,
            ))
        statuses = {result.status for result in results.values()}
        if products:
            status = "success" if statuses == {"success"} and any(item.product_url for item in products) else "partial"
        else:
            status = next((value for value in ("error", "timeout", "unavailable", "disabled") if value in statuses), "no_results")
        attempts = [attempt for result in results.values() for attempt in result.attempts]
        links = {link.url: link for result in results.values() for link in result.merchant_search_links}
        return ProductSearchMetadata(
            product_search_used=bool(products), product_search_status=status,
            product_queries=list(dict.fromkeys(attempt.query for attempt in attempts)) or list(results),
            products=products, product_groups=groups, product_attempts=attempts, merchant_search_links=list(links.values()),
            product_price_order=any(target.request.price_order for target in targets),
        )


def purchase_answer(metadata: ProductSearchMetadata, *, cards: bool = False) -> str:
    fallback = "\n\n공식 상품 검색 페이지\n" + "\n".join(
        f"- [{link.merchant}]({link.url})" for link in metadata.merchant_search_links
    ) if metadata.merchant_search_links else ""
    pricing = ""
    if metadata.product_price_order:
        pricing = ("비교할 수 있는 표시 가격을 낮은 순서로 정리했습니다. 배송비와 옵션별 가격은 판매처에서 확인해야 합니다."
                   if any(item.price is not None for item in metadata.products)
                   else "확인된 판매가가 없어 더 저렴한 상품을 순서대로 비교할 수 없습니다.") + "\n\n"
    if metadata.products:
        if cards:
            return f"{pricing}{fallback}".strip()
        if any(item.product_url for item in metadata.products):
            return pricing + "검색에서 찾은 구매 후보를 상품 카드에 정리했습니다. 주문 전에 판매 페이지에서 가격과 재고를 확인하고, 기존 부품의 규격과 비교하세요." + fallback
        return pricing + "상품을 찾아볼 수 있는 판매처 검색·비교 페이지를 카드에 정리했습니다. 개별 판매 상품은 확인되지 않았습니다." + fallback
    return pricing + {
        "skipped": "상품 검색이 생략됐습니다. 온라인 구매 후보를 보려면 상품 검색을 켜 주세요.",
        "disabled": "현재 상품 검색이 꺼져 있습니다.",
        "blocked": "이 요청에 포함된 정보나 안전 조건 때문에 상품 검색을 진행할 수 없습니다.",
        "no_query": "온라인에서 찾을 공구나 부품의 종류를 조금 더 구체적으로 알려 주세요.",
        "unavailable": "지금은 상품 검색 서버에 연결할 수 없습니다.",
        "timeout": "상품 검색 시간이 초과됐습니다.",
        "error": "검색 엔진 응답에 문제가 생겨 구매 후보를 확인하지 못했습니다.",
    }.get(metadata.product_search_status, "검색 결과에서 관련 구매 후보를 찾지 못했습니다.") + fallback
