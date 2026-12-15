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
    RETAIL_TRADES, ProductKind, direct_queries, online_purchase_requested, product_kind,
    product_query, purchase_is_local, wants_purchase,
)
from app.product_results import product_key, rank_products
from app.product_schema import ProductGroup, ProductResult, ProductSearchMetadata, ProductSearchResponse, ProductStatus
from app.repair_safety import detect_hazards
from app.repair_schema import RepairItem, RepairResult
from app.schemas import ChatRequest
from app.search_query import check_search_privacy, local_only
from app.searxng import SearXNGClient

_ERROR_STATUS: dict[int, ProductStatus] = {400: "blocked", 503: "unavailable", 504: "timeout"}


class ProductProvider(Protocol):
    @property
    def enabled(self) -> bool: ...

    async def find(self, kind: ProductKind, query: str, timeout: float) -> ProductSearchResponse: ...


class SearXNGProductProvider:
    def __init__(self, client: SearXNGClient) -> None:
        self._client = client

    @property
    def enabled(self) -> bool:
        return self._client.product_enabled

    async def find(self, kind: ProductKind, query: str, timeout: float) -> ProductSearchResponse:
        hits, failed, partial = await self._client.product_hits(query, timeout)
        results = rank_products(hits, kind, query)
        status = ("partial" if results else "error") if partial else ("success" if results else "no_results")
        return ProductSearchResponse(query=query, status=status, results=results, failed_engines=failed)


@dataclass(slots=True)
class ProductTarget:
    kind: ProductKind
    query: str
    item: RepairItem | None = None
    category: Literal["query", "tool", "part"] = "query"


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
        self._cache: OrderedDict[str, tuple[float, ProductSearchResponse]] = OrderedDict()
        self._pending: dict[str, asyncio.Task[ProductSearchResponse]] = {}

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
                    return await self._provider.find(target.kind, target.query, timeout)
        except TimeoutError:
            return ProductSearchResponse(query=target.query, status="timeout")
        except ApiError as exc:
            code = exc.detail.code
            status = "disabled" if code == "product_search_disabled" else _ERROR_STATUS.get(exc.status_code, "error")
            return ProductSearchResponse(query=target.query, status=status)

    def _record(self, query: str, task: asyncio.Task[ProductSearchResponse]) -> None:
        self._pending.pop(query, None)
        if task.cancelled() or task.exception() is not None:
            return
        result = task.result()
        if result.status not in {"success", "no_results", "partial"}:
            return
        ttl = 300 if result.status == "success" else 45
        self._cache[query] = monotonic() + ttl, result
        if len(self._cache) > 128:
            self._cache.popitem(last=False)

    async def _lookup(self, target: ProductTarget) -> ProductSearchResponse:
        cached = self._cache.get(target.query)
        if cached and cached[0] > monotonic():
            self._cache.move_to_end(target.query)
            return cached[1].model_copy(update={"cached": True})
        self._cache.pop(target.query, None)
        task = self._pending.get(target.query)
        if task is None:
            task = asyncio.create_task(self._find(target))
            self._pending[target.query] = task
            task.add_done_callback(lambda done: self._record(target.query, done))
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
        query, terms = direct_queries(text)
        if detect_hazards(query):
            raise ApiError(400, "product_search_restricted", "위험한 작업은 점검 범위를 확인하는 것이 우선입니다.")
        if not self.enabled:
            raise ApiError(503, "product_search_disabled", "상품 검색이 비활성화되어 있습니다.")
        if not terms:
            raise ApiError(400, "invalid_product_query", "온라인에서 찾을 공구나 부품의 이름을 입력해 주세요.")
        targets = [ProductTarget(kind, search) for kind, search in terms]
        results = await self._batch(targets)
        maximum = min(limit or self.settings.product_search_max_results, self.settings.product_search_max_total)
        metadata = self._collect(targets, results, maximum, per_query=maximum)
        return ProductSearchResponse(
            query=query, status=metadata.product_search_status, results=metadata.products,
            failed_engines=list(dict.fromkeys(engine for result in results.values() for engine in result.failed_engines)),
            cached=bool(results) and all(result.cached for result in results.values()),
        )

    async def for_chat(
        self, mode: str, text: str, *, history: list[str], report: RepairResult | None = None, nearby: bool = False,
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
        if mode == "auto" and report is None and not wants_purchase(text):
            return ProductSearchMetadata()
        if not self.enabled:
            return ProductSearchMetadata(product_search_status="disabled")
        try:
            for turn in history:
                check_search_privacy(turn)
            if report is None:
                _, terms = direct_queries(text)
                targets = [ProductTarget(kind, query) for kind, query in terms]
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
        requested = {kind.name: query for kind, query in direct_queries(text)[1]} if explicit else {}
        targets = []
        for category, items in (("part", report.parts), ("tool", report.tools)):
            for item in items:
                kind = product_kind(item.name, report.issue_area)
                if kind is None or (requested and kind.name not in requested):
                    continue
                if item.purchase_condition and not kind.aliases.search(text):
                    continue
                targets.append(ProductTarget(kind, requested.get(kind.name) or product_query(kind), item, category))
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
                name=target.item.name if target.item else target.kind.name, query=target.query,
                product_ids=matches, compatibility_note=target.kind.compatibility,
            ))
        statuses = {result.status for result in results.values()}
        if products:
            status = "success" if statuses == {"success"} and any(item.product_url for item in products) else "partial"
        else:
            status = next((value for value in ("error", "timeout", "unavailable", "disabled") if value in statuses), "no_results")
        return ProductSearchMetadata(
            product_search_used=bool(products), product_search_status=status, product_queries=list(results),
            products=products, product_groups=groups,
        )


def purchase_answer(metadata: ProductSearchMetadata) -> str:
    if metadata.products:
        if any(item.product_url for item in metadata.products):
            return "검색에서 찾은 구매 후보를 상품 카드에 정리했습니다. 주문 전에 판매 페이지에서 가격과 재고를 확인하고, 기존 부품의 규격과 비교하세요."
        return "상품을 찾아볼 수 있는 판매처 검색·비교 페이지를 카드에 정리했습니다. 개별 판매 상품은 확인되지 않았습니다."
    return {
        "skipped": "상품 검색이 생략됐습니다. 온라인 구매 후보를 보려면 상품 검색을 켜 주세요.",
        "disabled": "현재 상품 검색이 꺼져 있습니다.",
        "blocked": "이 요청에 포함된 정보나 안전 조건 때문에 상품 검색을 진행할 수 없습니다.",
        "no_query": "온라인에서 찾을 공구나 부품의 종류를 조금 더 구체적으로 알려 주세요.",
        "unavailable": "지금은 상품 검색 서버에 연결할 수 없습니다.",
        "timeout": "상품 검색 시간이 초과됐습니다.",
        "error": "검색 엔진 응답에 문제가 생겨 구매 후보를 확인하지 못했습니다.",
    }.get(metadata.product_search_status, "검색 결과에서 관련 구매 후보를 찾지 못했습니다.")
