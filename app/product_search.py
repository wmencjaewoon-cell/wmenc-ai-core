import asyncio
import json
from collections import Counter, OrderedDict
from dataclasses import dataclass, replace
from time import monotonic
from typing import Literal, Protocol

from app.config import Settings
from app.errors import ApiError
from app.ollama import OllamaClient
from app.product_catalog import (
    RETAIL_TRADES, ProductCriteria, direct_criteria, online_purchase_requested, product_kind, purchase_is_local, retail_trades,
    wants_purchase,
)
from app.product_images import ProductImages, distinct_product_images
from app.product_merchants import DETAIL_SCOPES, MAIN_MARKETPLACES, MERCHANTS, SPECIALIST_SCOPES, merchant_search_url
from app.product_pages import PublicProductPages
from app.product_results import order_products, product_key, product_search_title, rank_products
from app.product_schema import (
    MerchantSearchLink, ProductGroup, ProductResult, ProductSearchAttempt, ProductSearchMetadata, ProductSearchResponse,
    ProductStatus,
)
from app.repair_safety import detect_hazards, manual_store_term
from app.repair_schema import RepairItem, RepairResult
from app.schemas import ChatRequest
from app.search_query import MAX_QUERY_LENGTH, check_search_privacy, local_only, validate_public_query
from app.search_results import clean_text
from app.searxng import SearXNGClient

_ERROR_STATUS: dict[int, ProductStatus] = {400: "blocked", 503: "unavailable", 504: "timeout"}
_INDEX_ENGINES = ("naver", "yahoo")
_PATH_ENGINES = ("yahoo", "bing", "google")


def _index_unavailable(attempt: ProductSearchAttempt) -> bool:
    if attempt.error_code:
        return True
    severe = {"captcha", "rate_limited", "access_denied", "timeout", "unavailable", "http_error"}
    blocked = {issue.engine for issue in attempt.engine_failures if issue.suspended or issue.reason in severe}
    selected = set(attempt.engines or _INDEX_ENGINES)
    return attempt.provider_candidates == 0 and selected <= blocked


@dataclass(frozen=True, slots=True)
class ProductIndexQuery:
    terms: str
    merchant: str | None = None
    scope: str | None = None
    engines: tuple[str, ...] = ()


def _store_queries(request: ProductCriteria, merchant: str) -> list[ProductIndexQuery]:
    scopes = DETAIL_SCOPES.get(merchant, MERCHANTS[merchant].domains[:1])
    terms = request.index_terms
    if merchant == "coupang" and request.kind.index_alias:
        terms = request.kind.index_alias + terms[len(request.kind.name):]
    return [ProductIndexQuery(terms, merchant, scope, _PATH_ENGINES if merchant == "coupang" else _INDEX_ENGINES)
            for scope in scopes]


def _detail_merchants(results: list[ProductResult]) -> set[str]:
    return {item.merchant_id or item.merchant for item in results if item.link_type == "product_page"}


def _enough_details(merchants: set[str]) -> bool:
    return len(merchants) >= 3 and len(merchants & set(MAIN_MARKETPLACES)) >= 2


def _include_preview(details: list[ProductResult], visible: int) -> None:
    """Keep one equally relevant illustrated listing inside the check/display limit."""
    if len(details) <= visible or any(item.image_url for item in details[:visible]):
        return
    for index, item in enumerate(details[visible:], visible):
        if item.image_url and item.specification_match != "unconfirmed":
            details.insert(visible - 1, details.pop(index))
            return


class ProductProvider(Protocol):
    @property
    def enabled(self) -> bool: ...

    async def find(
        self, request: ProductCriteria, timeout: float, *, expand: bool, search_images: bool,
    ) -> ProductSearchResponse: ...


class SearXNGProductProvider:
    def __init__(self, client: SearXNGClient) -> None:
        self._client = client
        self._pages = PublicProductPages() if client.settings.product_page_metadata_enabled else None
        self._images = ProductImages(client) if client.settings.product_image_search_enabled and client.image_enabled else None
        self._index_slots = asyncio.Semaphore(4)

    @property
    def enabled(self) -> bool:
        return self._client.product_enabled

    async def find(
        self, request: ProductCriteria, timeout: float, *, expand: bool, search_images: bool,
    ) -> ProductSearchResponse:
        query = request.query
        attempts: list[ProductSearchAttempt] = []
        results: list[ProductResult] = []
        deadline = monotonic() + timeout
        index_deadline = deadline - min(.06, timeout / 4)

        async def lookup(*probes: ProductIndexQuery) -> None:
            if monotonic() >= index_deadline:
                return
            suspended = {issue.engine for attempt in attempts for issue in attempt.engine_failures if issue.suspended}
            active = []
            for probe in probes:
                engines = tuple(engine for engine in probe.engines if engine not in suspended)
                if engines or not probe.engines:
                    active.append(replace(probe, engines=engines))
            for attempt, candidates in await asyncio.gather(
                *(self._lookup(request, probe, index_deadline) for probe in active),
            ):
                attempts.append(attempt)
                results.extend(candidates)

        if request.merchant:
            probes = _store_queries(request, request.merchant)
            for probe in probes:
                await lookup(probe)
                if not attempts or _index_unavailable(attempts[-1]):
                    break
                matched = [item for item in results if item.product_url and item.specification_match != "unconfirmed"]
                if matched:
                    # Some indexes provide titles only. One unused index may supply
                    # a thumbnail together with its own, independently ranked listing.
                    extra = tuple(engine for engine in _INDEX_ENGINES if engine not in probe.engines)
                    if (extra and search_images and self._images and not any(item.image_url for item in matched)
                            and index_deadline - monotonic() >= 4):
                        await lookup(replace(probe, terms=request.terms, engines=extra))
                    break
            else:
                # Some engines ignore path restrictions. Change the index or
                # spelling once, keeping the store, brand and dimensions intact.
                primary = probes[0]
                if primary.engines != _INDEX_ENGINES:
                    await lookup(replace(primary, terms=request.terms, engines=_INDEX_ENGINES))
                elif request.specs:
                    alias = request.kind.index_alias or request.kind.name.replace(" ", "")
                    alternative = alias + request.terms[len(request.kind.name):]
                    if alternative != primary.terms:
                        await lookup(replace(primary, terms=alternative))
        else:
            await lookup(ProductIndexQuery(f"{request.index_terms} 구매"))
            merchants = _detail_merchants(results)
            if expand and attempts and not _index_unavailable(attempts[0]) and not _enough_details(merchants):
                await lookup(*(_store_queries(request, key)[0] for key in ("coupang", "gmarket") if key not in merchants))
                merchants = _detail_merchants(results)
                if not _enough_details(merchants):
                    supplements = [_store_queries(request, key)[0] for key in ("naver", "auction", "11st", "daiso")
                                   if key not in merchants]
                    specialist = next((domain for trade in (request.kind.name, *retail_trades(request.terms))
                                       for domain in SPECIALIST_SCOPES.get(trade, ())), None)
                    if specialist:
                        supplements.insert(1, ProductIndexQuery(request.index_terms, scope=specialist, engines=_INDEX_ENGINES))
                    await lookup(*supplements[:4])

        ordered = order_products(results, request.price_order)
        stores_with_details = _detail_merchants(ordered)
        checked: dict[str, int] = {}
        image_checks: dict[str, int] = {}
        if stores_with_details:
            details = [item for item in ordered if item.product_url is not None]
            visible = self._client.settings.product_search_max_results
            promote_preview = (request.merchant and search_images and self._images and not request.price_order
                               and request.minimum_price is None and request.maximum_price is None)
            if promote_preview:
                _include_preview(details, visible)
            if self._pages and (page_budget := min(3.5, deadline - monotonic() - min(.03, timeout / 5))) >= .25:
                details, checked = await self._pages.enrich(
                    details, request, page_budget, self._client.settings.product_search_max_results,
                )
            eligible = [item for item in details if request.price_matches(item.price)]
            if len(eligible) != len(details):
                checked["price_condition_unmet"] = len(details) - len(eligible)
            details = eligible
            stores_with_details = _detail_merchants(details)
            ordered = order_products(details, request.price_order) if details else [
                item for item in ordered if item.product_url is None
            ]
            if details and search_images and self._images:
                if promote_preview:
                    _include_preview(ordered, visible)
                budget = min(5.0, deadline - monotonic() - min(.1, timeout / 4))
                if budget >= .2:
                    ordered, image_checks = await self._images.enrich(
                        ordered, request, budget, self._client.settings.product_search_max_results,
                    )
        attempted_stores = list(dict.fromkeys(attempt.merchant_id for attempt in attempts if attempt.merchant_id))
        if request.merchant and request.merchant not in attempted_stores:
            attempted_stores.append(request.merchant)
        if expand and not ordered and not attempted_stores:
            attempted_stores.extend(("coupang", "naver"))
        links = [MerchantSearchLink(merchant_id=key, merchant=MERCHANTS[key].name, url=url)
                 for key in attempted_stores if key not in stores_with_details
                 if (url := merchant_search_url(key, request.terms)) is not None]
        failed_engines = list(dict.fromkeys(engine for attempt in attempts for engine in attempt.failed_engines))
        errors = {attempt.status for attempt in attempts} - {"success", "no_results"}
        if ordered:
            status = "partial" if errors or not stores_with_details else "success"
        else:
            status = next((value for value in ("timeout", "unavailable", "error", "blocked") if value in errors),
                          "timeout" if not attempts else "no_results")
        return ProductSearchResponse(query=query, status=status, results=ordered, failed_engines=failed_engines,
                                     attempts=attempts, merchant_search_links=links, metadata_checks=checked,
                                     image_checks=image_checks)

    async def _lookup(
        self, request: ProductCriteria, probe: ProductIndexQuery, deadline: float,
    ) -> tuple[ProductSearchAttempt, list[ProductResult]]:
        start = monotonic()
        query = f"{probe.terms} site:{probe.scope}" if probe.scope else probe.terms
        fields = dict(query=query, merchant_id=probe.merchant, scope=probe.scope, engines=list(probe.engines))
        try:
            async with asyncio.timeout(max(.001, deadline - monotonic())):
                async with self._index_slots:
                    budget = min(5.0 if probe.scope is None else 3.8, max(.001, deadline - monotonic()))
                    hits, failed, failures = await self._client.product_hits(probe.terms, budget, scope=probe.scope, engines=probe.engines)
        except TimeoutError:
            return ProductSearchAttempt(**fields, status="timeout", error_code="searxng_timeout",
                                        elapsed_ms=round((monotonic() - start) * 1000)), []
        except ApiError as exc:
            return ProductSearchAttempt(**fields, status=_ERROR_STATUS.get(exc.status_code, "error"),
                                        error_code=exc.detail.code, elapsed_ms=round((monotonic() - start) * 1000)), []

        excluded: Counter[str] = Counter()
        indexed: Counter[str] = Counter()
        engine_hits: Counter[str] = Counter()
        for hit in hits:
            if isinstance(hit, dict):
                engines = hit.get("engines")
                names = engines if isinstance(engines, list) else [hit.get("engine")]
                engine_hits.update({name for raw in names if (name := clean_text(raw, 80))})
        candidates = rank_products(hits, request, merchant=probe.merchant,
                                   scoped_host=probe.scope.split("/", 1)[0] if probe.scope and not probe.merchant else None,
                                   exclusions=excluded, indexed=indexed)
        status = ("partial" if candidates else "error" if not hits else "no_results") if failed else (
            "success" if candidates else "no_results"
        )
        return ProductSearchAttempt(
            **fields, status=status, provider_candidates=len(hits), results=len(candidates),
            indexed_detail_pages=indexed["product_page"], detail_pages=sum(item.product_url is not None for item in candidates),
            elapsed_ms=round((monotonic() - start) * 1000), engine_hits=dict(engine_hits),
            exclusions=dict(excluded), failed_engines=failed, engine_failures=failures,
        ), candidates


ProductCacheKey = tuple[str, str | None, bool, int | None, int | None, bool, bool]


@dataclass(slots=True)
class ProductTarget:
    request: ProductCriteria
    item: RepairItem | None = None
    category: Literal["query", "tool", "part"] = "query"
    expand: bool = False
    search_images: bool = True

    @property
    def query(self) -> str:
        return self.request.query

    @property
    def cache_key(self) -> ProductCacheKey:
        return (self.query, self.request.merchant, self.request.price_order, self.request.minimum_price,
                self.request.maximum_price, self.expand, self.search_images)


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
        self._cache: OrderedDict[ProductCacheKey, tuple[float, ProductSearchResponse]] = OrderedDict()
        self._pending: dict[ProductCacheKey, asyncio.Task[ProductSearchResponse]] = {}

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
        deadline = monotonic() + timeout
        try:
            async with asyncio.timeout(timeout):
                async with self._slots:
                    return await self._provider.find(
                        target.request, deadline - monotonic(), expand=target.expand, search_images=target.search_images,
                    )
        except TimeoutError:
            return ProductSearchResponse(query=target.query, status="timeout")
        except ApiError as exc:
            code = exc.detail.code
            status = "disabled" if code == "product_search_disabled" else _ERROR_STATUS.get(exc.status_code, "error")
            return ProductSearchResponse(query=target.query, status=status)

    def _record(self, key: ProductCacheKey, task: asyncio.Task[ProductSearchResponse]) -> None:
        self._pending.pop(key, None)
        if task.cancelled() or task.exception() is not None:
            return
        result = task.result()
        if result.status not in {"success", "no_results", "partial"}:
            return
        ttl = (300 if result.status == "success" else 120) if any(item.product_url for item in result.results) else 35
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
        query, terms = direct_criteria(text, plain_item=True)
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
            metadata_checks=metadata.product_metadata_checks,
            image_checks=metadata.product_image_checks,
        )

    async def for_chat(
        self, mode: str, text: str, *, history: list[str], report: RepairResult | None = None, nearby: bool = False,
        criteria: ProductCriteria | None = None, search_images: bool = True,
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
        if not self.enabled and (report is None or not self.settings.product_search_enabled):
            return ProductSearchMetadata(product_search_status="disabled")
        try:
            for turn in history:
                check_search_privacy(turn)
            if report is None:
                terms = [criteria] if criteria else direct_criteria(text)[1]
                targets = [ProductTarget(choice, expand=index == 0 and (criteria is not None or wants_purchase(text)))
                           for index, choice in enumerate(terms)]
            else:
                targets = self._repair_targets(report, text, online=online)
        except ApiError as exc:
            return ProductSearchMetadata(product_search_status="blocked" if exc.detail.code == "web_search_blocked" else "no_query")
        if not targets:
            metadata = ProductSearchMetadata(product_search_status="no_query")
            if (report and report.procedure_status == "validated" and not report.clarification
                    and not report.validation_failure_codes and not (online and direct_criteria(text)[1])):
                # Unknown items remain local. Only a user action opens the marketplace.
                for item in [*report.parts, *report.tools]:
                    if item.purchase_condition or not (term := manual_store_term(item.name)):
                        continue
                    if not any(term in step.description for step in report.repair_steps):
                        continue
                    metadata.merchant_search_links = [
                        MerchantSearchLink(merchant_id=key, merchant=MERCHANTS[key].name,
                                           url=url, product_title=term)
                        for key in MAIN_MARKETPLACES[:2] if (url := merchant_search_url(key, term))
                    ]
                    break
            return metadata
        for target in targets:
            target.search_images = search_images
        if self.enabled:
            results = await self._batch(targets)
            metadata = self._collect(targets, results, self.settings.product_search_max_total)
        else:
            # The feature is enabled but no search provider is configured.
            metadata = ProductSearchMetadata(product_search_status="unavailable")
        # A store search link is not evidence of a compatible item or available stock.
        if (report is not None and not metadata.products and not metadata.merchant_search_links
                and metadata.product_search_status in {"no_results", "timeout", "error", "unavailable"}
                and targets[0].category == "part" and not targets[0].request.merchant):
            terms = targets[0].request.terms
            metadata.merchant_search_links = [
                MerchantSearchLink(merchant_id=key, merchant=MERCHANTS[key].name, url=url, product_title=terms)
                for key in MAIN_MARKETPLACES[:2] if (url := merchant_search_url(key, terms))
            ]
        return metadata

    @staticmethod
    def _repair_targets(report: RepairResult, text: str, *, online: bool) -> list[ProductTarget]:
        requested = {criteria.kind.name: criteria for criteria in direct_criteria(text)[1]} if online else {}
        expand = online or wants_purchase(text)
        targets = []
        for category, items in (("part", report.parts), ("tool", report.tools)):
            for item in items:
                kind = product_kind(item.name, report.issue_area)
                if kind is None or (requested and kind.name not in requested):
                    continue
                if item.purchase_condition and not kind.aliases.search(text):
                    continue
                targets.append(ProductTarget(requested.get(kind.name) or ProductCriteria(kind), item, category,
                                             expand=expand and not targets))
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
        for index, item in enumerate(products):
            if item.link_type != "product_page" or item.link_status == "verified" or item.merchant_id not in MERCHANTS:
                continue
            try:
                title = product_search_title(item.title)
                terms = validate_public_query(title[:MAX_QUERY_LENGTH])
            except ApiError:
                # A private or malformed index title must never reach a search URL.
                target = next((t for t in targets if item.id in ids.get(t.query, ())), None)
                if target is None:
                    continue
                terms = title = target.request.terms
            url = merchant_search_url(item.merchant_id, terms)
            if url:
                # A robots-only result says nothing about browser access. Keep that
                # secondary action, but suppress a detail page known to reject requests.
                hide = (item.link_status == "access_restricted" and item.link_evidence
                        and item.link_evidence.reason in {"page_access_denied", "access_denied", "rate_limited", "host_backoff"})
                products[index] = item.model_copy(update={
                    "fallback_search_url": url, "product_url": None if hide else item.product_url,
                })
                links.setdefault(url, MerchantSearchLink(merchant_id=item.merchant_id, merchant=item.merchant,
                                                         url=url, product_id=item.id, product_title=title))
        checked: Counter[str] = Counter()
        image_checks: Counter[str] = Counter()
        for result in results.values():
            checked.update(result.metadata_checks)
            image_checks.update(result.image_checks)
        return ProductSearchMetadata(
            product_search_used=bool(products), product_search_status=status,
            product_queries=list(dict.fromkeys(attempt.query for attempt in attempts)) or list(results),
            products=distinct_product_images(products), product_groups=groups, product_attempts=attempts,
            merchant_search_links=list(links.values()),
            product_price_order=any(target.request.price_order for target in targets),
            product_metadata_checks=dict(checked),
            product_image_checks=dict(image_checks),
        )


def purchase_answer(metadata: ProductSearchMetadata, *, cards: bool = False) -> str:
    links = []
    for link in metadata.merchant_search_links:
        label = f"{link.merchant} · {link.product_title}" if link.product_title else link.merchant
        label = label.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        links.append(f"- [{label}]({link.url})")
    fallback = "\n\n공식 상품 검색 페이지\n" + "\n".join(links) if links else ""
    restricted = {item.id: item.merchant for item in metadata.products if item.link_status == "access_restricted"}
    notice = ""
    if restricted:
        stores = ", ".join(dict.fromkeys(restricted.values()))
        # Use the validated shopping terms, never the index title, URL or raw chat message.
        terms = dict.fromkeys(group.query.removesuffix(" 구매") for group in metadata.product_groups
                              if any(pid in restricted for pid in group.product_ids))
        keywords = ", ".join(f"`{term}`" for term in terms if term and "`" not in term) or "카드의 상품명"
        notice = (f"Core에서 {stores} 상세 페이지를 확인하지 못했습니다. "
                  "공식 검색 링크도 열리지 않으면 아래 검색어를 복사해 판매처 앱이나 홈페이지에서 직접 검색해 보세요."
                  f"\n\n{keywords}")
    elif any(item.link_status in {"unverified", "removed_or_discontinued"} and item.fallback_search_url
             for item in metadata.products):
        notice = "상품명으로 검색하는 판매처 공식 검색 링크를 이용할 수 있습니다."
    pricing = ""
    if metadata.product_price_order:
        pricing = ("비교할 수 있는 표시 가격을 낮은 순서로 정리했습니다. 배송비와 옵션별 가격은 판매처에서 확인해야 합니다."
                   if any(item.price is not None for item in metadata.products)
                   else "확인된 판매가가 없어 더 저렴한 상품을 순서대로 비교할 수 없습니다.") + "\n\n"
    if metadata.products:
        if cards:
            return f"{pricing}{notice}{fallback}".strip()
        if any(item.link_type == "product_page" for item in metadata.products):
            return (pricing + "검색에서 찾은 상품을 카드에 정리했습니다. 가격·재고와 규격은 판매처에서 확인해 주세요."
                    + (f"\n\n{notice}" if notice else "") + fallback)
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
