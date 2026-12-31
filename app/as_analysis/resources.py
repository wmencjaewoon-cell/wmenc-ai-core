"""Presentation for validated A/S results. No ordering, reservations or payment."""
import asyncio
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.as_analysis.rules import SERVICE_TRADES
from app.as_analysis.targets import compact
from app.as_analysis.visuals import RepairVisuals
from app.errors import ApiError
from app.nearby import NearbySearch, NearbySearchRequest
from app.product_catalog import RETAIL_TRADES, part_purchase_condition, product_kind, retail_trades, verified_item_store_types
from app.product_merchants import MAIN_MARKETPLACES, MERCHANTS, merchant_search_url
from app.repair_safety import manual_store_term, public_text
from app.supabase import SupabaseSession
from app.tool_schema import NearbyResult
from app.user_schema import LocationInput


class ShopLink(BaseModel):
    merchant: str
    query: str
    url: str
    kind: Literal["search"] = "search"


class Supply(BaseModel):
    item_id: str
    name: str
    kind: Literal["part", "tool"]
    condition: str | None = None
    compatibility: str | None = None
    step_ids: list[str] = Field(default_factory=list)
    store_types: list[str] = Field(default_factory=list)
    online: list[ShopLink] = Field(default_factory=list)
    # The client may offer an enquiry, but this never implies stock or availability.
    inquiry: Literal["supply"] = "supply"


class ReportResources(BaseModel):
    items: list[Supply] = Field(default_factory=list)
    repair_inquiry: bool = False
    shops: NearbyResult | None = None
    professionals: NearbyResult | None = None
    photo_status: Literal["off", "unavailable", "partial", "complete", "not_applicable"] = "not_applicable"
    notice: str | None = None


def supply(name: str, item_id: str, category: Literal["part", "tool"], area: str,
           condition: str | None, store_types: list[str], online: bool, *, in_step: bool = False) -> Supply:
    # Only offer click-through searches for materials used in a validated procedure.
    kind = product_kind(name, area)
    links = []
    if online and public_text(name, passive=True):
        query = kind.name if kind else manual_store_term(name) if in_step else None
        if query:
            links = [ShopLink(merchant=MERCHANTS[key].name, query=query, url=url)
                     for key in MAIN_MARKETPLACES[:2] if (url := merchant_search_url(key, query))]
    stores = list(dict.fromkeys([*verified_item_store_types(name), *store_types]))
    return Supply(name=name, item_id=item_id, kind=category, condition=condition, online=links,
                  compatibility=kind.compatibility if kind else None,
                  store_types=[s for s in stores if public_text(s, passive=True)][:4])


def supply_keys(items: list[Supply]) -> tuple[str, ...]:
    # Cover at least one trade per item before allocating additional matches.
    groups = []
    for item in items:
        if item.condition:
            continue
        by_label = [key for key, entry in RETAIL_TRADES.items() if entry.label in item.store_types]
        keys = list(dict.fromkeys([*by_label, *retail_trades(item.name)]))
        if keys:
            groups.append(keys)
    return tuple(dict.fromkeys(group[i] for i in range(4) for group in groups if i < len(group)))[:6]


async def report_resources(report: dict, visuals: RepairVisuals, *, validated: bool, include_images: bool,
                           online: bool, location: LocationInput | None, home_id: UUID | None,
                           nearby: NearbySearch, session: SupabaseSession) -> ReportResources:
    out = ReportResources()
    action = report["recommended_action"]
    if (report.get("clarification") or report.get("hazards") or report.get("safety_uncertain")
            or report.get("risk_level") == "high" or action not in {"self_repair", "complex", "expert_required"}):
        return out
    if action == "self_repair":
        if not (validated and visuals.steps and report["risk_level"] == "low"):
            return out
        steps = {s.step_id for s in visuals.steps if s.phase in {"repair", "remove", "compatibility"}}
        linked = {sid for image in visuals.images if image.kind == "repair_step" for sid in image.related_step_ids}
        out.photo_status = ("off" if not include_images else "unavailable" if not steps.intersection(linked)
                            else "complete" if steps <= linked else "partial")
        stores = {s["item"]: s["store_types"] for s in report.get("purchase_search", [])}
        for category, entries in (("part", visuals.parts), ("tool", visuals.tools)):
            for item in entries:
                if not item.id or not public_text(item.name, passive=True):
                    continue
                if category == "part":
                    item.purchase_condition = part_purchase_condition(item.name, report.get("parts", []))
                ids = [s.step_id for s in visuals.steps if compact(item.name) in compact(s.detail)]
                row = supply(item.name, item.id, category, report["issue_area"], item.purchase_condition,
                             stores.get(item.name, []), online, in_step=bool(ids))
                row.step_ids = ids
                out.items.append(row)
        if out.items:
            out.notice = ("판매처 검색용 정보입니다. 규격과 구성품을 먼저 대조하고 재고와 당일 수령 가능 여부는 판매처에 확인하세요.")
    out.repair_inquiry = True
    keys = supply_keys(out.items)
    terms = [term for term in report.get("service_search", []) if term in SERVICE_TRADES][:2]
    if location is None and home_id is None:
        if keys:
            out.shops = NearbyResult(status="location_required", kind="product_store")
        if terms:
            out.professionals = NearbyResult(status="location_required", kind="repair_service")
        return out

    async def lookup(query: str, trades: tuple[str, ...] = ()) -> NearbyResult:
        request = NearbySearchRequest(query=query, location=location, home_id=home_id)
        try:
            async with asyncio.timeout(5):
                return await nearby.search(request, session, supply_trades=trades)
        except (ApiError, TimeoutError):
            return NearbyResult(status="unavailable", kind="product_store" if trades else "repair_service")

    async def providers():
        if not terms:
            return None
        first = await lookup(terms[0])
        if first.status == "no_results" and len(terms) > 1 and terms[1] not in first.queries:
            other = await lookup(terms[1])
            other.queries = list(dict.fromkeys(first.queries + other.queries))
            return other
        return first

    async def supplies():
        return await lookup(RETAIL_TRADES[keys[0]].query, keys) if keys else None

    out.shops, out.professionals = await asyncio.gather(supplies(), providers())
    return out
