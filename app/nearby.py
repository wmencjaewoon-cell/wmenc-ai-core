import asyncio
import re
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.as_analysis.rules import FURNITURE_SERVICE, SERVICE_ALTERNATIVES, SERVICE_TRADES
from app.as_analysis.targets import TARGETS, compact, mentions_target
from app.errors import ApiError
from app.kakao import KAKAO_MAX_RADIUS_M, KakaoLocalClient
from app.ollama import OllamaClient
from app.product_catalog import RETAIL_TRADES, explicit_retail, retail_trades, unlisted_product, wants_purchase
from app.product_search import classify_retail_trades
from app.search_query import check_search_privacy, normalize_query
from app.supabase import SupabaseSession, auth_required
from app.tool_schema import NearbyPlace, NearbyResult
from app.user_context import UserContextService, coarse_region
from app.user_context_chat import named_search_region
from app.user_schema import LocationInput

_HOME = re.compile(r"(?:우리|내|저희)\s*집|(?:등록|선택|기본)(?:한|된)?\s*집")
_CURRENT = re.compile(r"내\s*(?:주변|근처|인근)|현재\s*위치")
_SERVICE = re.compile(r"수리\s*(?:업체|점|기사)|설비\s*업체|전문\s*업체")
_TRADE_LOOKUP = re.compile(
    r"(?:내|우리집|집)?(?:주변|근처|인근|가까운|근방|동네)(?:의|에)?(?:"
    + "|".join(re.escape(compact(term)) for term in SERVICE_TRADES)
    + r")(?:업체|기사|점)(?:를|을)?(?:(?:찾아|알려|보여|추천해|검색해)(?:줘|주세요)?)?[.?!]*"
)
_FURNITURE = re.compile(r"가구|[싱씽]크대|붙박이장|수납장|경첩|장롱|옷장|문짝")
_PLUMBING = re.compile(r"배관|배수|하수|누수|막힘|수전|수도꼭지")
_REPAIR = re.compile(r"수리|보수|수선|리폼|복원|교체")
_SERVICE_CATEGORIES = re.compile(r"설비|수리|보수|누수|열쇠|인테리어|시공")
_NON_RETAIL = re.compile(r"음식점|카페|편의점|버스|철도역|주차장|통신사|병원|학교|아파트|공인중개사")
_NON_RETAIL_CODES = {"CS2", "PS3", "SC4", "AC5", "PK6", "OL7", "SW8", "BK9", "AG2", "AD5", "FD6", "CE7", "HP8", "PM9"}
_SERVICE_ONLY = re.compile(r"수리|보수|시공|설치|공사업|인테리어업체")
_RETAIL_NAME = re.compile(r"철물|공구|매장|판매|도매|대리점|상사|상회|자재|용품|건재|부속")
_MAX_QUERIES = 8
_MAX_PLACES = 8
_MASS_RETAIL = {"daiso", "household", "mart", "home_center"}
_STORE_NOTICE = "구매 가능성이 있는 판매점입니다. 방문 전 판매 여부와 재고를 확인해 주세요."
_SCOPE = Literal["home", "current", "area"]
_SOURCE = Literal["home", "current", "selected_region", "work_site"]


class NearbySearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    query: str = Field(min_length=2, max_length=4000)
    scope: _SCOPE | None = None
    home_id: UUID | None = None
    location: LocationInput | None = None
    radius_m: int | None = Field(default=None, strict=True, ge=1, le=KAKAO_MAX_RADIUS_M)


@dataclass(frozen=True, slots=True)
class _SearchCenter:
    source: _SOURCE
    coordinates: tuple[float, float] | None = field(default=None, repr=False)
    area: str | None = None
    radius: int | None = None


@dataclass(frozen=True, slots=True)
class _NearbyPlan:
    kind: Literal["retail", "product_store", "repair_service"] = "retail"
    trades: tuple[str, ...] = ()
    primary: tuple[tuple[str, str], ...] = ()
    classified: bool = False
    explicit: bool = False


def requests_home(text: str) -> bool:
    return bool(_HOME.search(text))


def trade_lookup_only(text: str) -> bool:
    """Only a catalog service lookup, with no symptom or work instructions."""
    return bool(_TRADE_LOOKUP.fullmatch(compact(text)))


def _queries(text: str) -> _NearbyPlan:
    if text in SERVICE_TRADES:
        return _NearbyPlan("repair_service", primary=((text, ""),))
    normalized = compact(text)
    labels = [term for term in SERVICE_TRADES if compact(term) in normalized]
    if _SERVICE.search(text) or (labels and trade_lookup_only(text)):
        # Prefer exact service phrases over broader categories, never the raw report.
        trades = labels or [t.trade for t in TARGETS if t.trade and mentions_target(text, t)]
        if not trades and re.search(r"수도|배관|수전|배수|욕실|누수|설비", text):
            trades = ["수도설비"]
        if not trades and re.search(r"열쇠|문손잡이|잠금", text):
            trades = ["열쇠 수리"]
        return _NearbyPlan("repair_service", primary=tuple((query, "") for query in dict.fromkeys(trades))[:2])
    if stores := explicit_retail(text)[:_MAX_QUERIES]:
        purchase = wants_purchase(text) and bool(retail_trades(text) or unlisted_product(text))
        return _NearbyPlan("product_store" if purchase else "retail", tuple(dict.fromkeys(key for key, _ in stores)),
                           tuple((query, key) for key, query in stores), explicit=True)
    return _product_plan(retail_trades(text))


def _product_plan(keys: tuple[str, ...], *, classified: bool = False) -> _NearbyPlan:
    keys = keys[:_MAX_QUERIES]
    return _NearbyPlan("product_store", keys, tuple((RETAIL_TRADES[key].query, key) for key in keys), classified)


def _match(place: NearbyPlace, plan: _NearbyPlan, query_trade: str) -> tuple[str, int] | None:
    leaf = place.category.rsplit(">", 1)[-1].strip()
    if _NON_RETAIL.search(leaf) or place.category_group_code in _NON_RETAIL_CODES:
        return None
    if plan.kind == "repair_service":
        if plan.primary and all(q in SERVICE_ALTERNATIVES or q == FURNITURE_SERVICE for q, _ in plan.primary):
            description = place.name + " " + leaf
            if _PLUMBING.search(description) or not _FURNITURE.search(description):
                return None
            return ("", 0) if _REPAIR.search(description) else None
        return ("", 0) if _SERVICE_CATEGORIES.search(leaf) else None
    if _SERVICE_ONLY.search(leaf) and not _RETAIL_NAME.search(place.name):
        return None

    # A chain name stays in its own bucket even when Kakao gives it a generic category.
    if "daiso" in plan.trades and RETAIL_TRADES["daiso"].evidence.search(place.name):
        return "daiso", 3
    if "mart" in plan.trades and place.category_group_code == "MT1":
        return "mart", 3
    evidence = {}
    for key in ((query_trade,) if plan.explicit else plan.trades):
        pattern = RETAIL_TRADES[key].evidence
        if pattern.search(leaf):
            evidence[key] = 3
        elif pattern.search(place.name) and (key in _MASS_RETAIL or _RETAIL_NAME.search(place.name) or
                                              not _SERVICE_ONLY.search(leaf)):
            evidence[key] = 2
    if not evidence:
        return None
    key = max(evidence, key=lambda candidate: (evidence[candidate], candidate == query_trade))
    return key, evidence[key]


def _rank_places(matches: dict[str, tuple[str, int, NearbyPlace]], plan: _NearbyPlan) -> list[NearbyPlace]:
    ordered = sorted(matches.values(), key=lambda item: (-item[1], item[2].distance_m, item[2].name))
    unique = {}
    for key, score, place in ordered:
        identity = (re.sub(r"\W", "", place.name).casefold(), re.sub(r"\s+", "", place.address))
        unique.setdefault(identity, (key, score, place))
    if plan.kind != "product_store":
        return sorted((place for _, _, place in unique.values()), key=lambda place: place.distance_m)[:_MAX_PLACES]
    groups: dict[str, list[NearbyPlace]] = {}
    for key, _, place in unique.values():
        groups.setdefault(key, []).append(place)
    # Reserve the first position in each represented trade before showing a second store from it.
    places = []
    for index in range(_MAX_PLACES):
        round_places = [items[index] for items in groups.values() if index < len(items)]
        places.extend(sorted(round_places, key=lambda place: place.distance_m))
        if not round_places or len(places) >= _MAX_PLACES:
            break
    return places[:_MAX_PLACES]


class NearbySearch:
    def __init__(self, kakao: KakaoLocalClient, default_radius: int, ollama: OllamaClient | None = None) -> None:
        self._kakao = kakao
        self._default_radius = default_radius
        self._ollama = ollama
        self._slots = asyncio.Semaphore(4)

    @property
    def enabled(self) -> bool:
        return self._kakao.enabled

    @staticmethod
    async def _center(payload: NearbySearchRequest, text: str, session: SupabaseSession | None) -> _SearchCenter | None:
        entries = payload.location if isinstance(payload.location, list) else [payload.location] if payload.location else []
        selected = {entry.source: entry for entry in entries}
        if len(selected) != len(entries):
            raise ApiError(400, "duplicate_location_source", "같은 유형의 위치는 한 개만 보내 주세요.")
        if area := named_search_region(text):
            selected_area = selected.get("selected_region")
            return _SearchCenter("selected_region", area=area, radius=selected_area.radius_m if selected_area else None)
        if payload.scope == "home" or payload.home_id is not None or (payload.scope is None and requests_home(text)):
            if session is None:
                raise auth_required()
            return _SearchCenter("home", await UserContextService(session).home_coordinates(payload.home_id))
        if payload.scope == "current" or (payload.scope is None and _CURRENT.search(text)):
            sources = ("current",)
        elif payload.scope == "area":
            sources = ("selected_region",)
        else:
            sources = ("selected_region", "work_site", "current")
        for source in sources:
            item = selected.get(source)
            if item is None or (source == "current" and not item.consent):
                continue
            point = ((item.latitude, item.longitude) if item.latitude is not None and item.longitude is not None else None)
            return _SearchCenter(source, point, coarse_region(item.address), item.radius_m)
        return None

    async def _lookup(self, query: str, point: tuple[float, float], radius: int) -> list[tuple[str, NearbyPlace]]:
        async with self._slots:
            return await self._kakao.search(query, point, radius)

    async def search(self, payload: NearbySearchRequest, session: SupabaseSession | None, *,
                     supply_trades: tuple[str, ...] = ()) -> NearbyResult:
        text = normalize_query(payload.query)
        # An internal trade label contains no place. In particular the suffix of
        # 수리 must never become a Korean administrative area ending in 리.
        location_text = "" if supply_trades or text in SERVICE_TRADES else text
        needs_home = payload.scope == "home" or payload.home_id is not None or (payload.scope is None and requests_home(text))
        if needs_home and session is None and named_search_region(location_text) is None:
            raise auth_required()
        plan = _product_plan(supply_trades) if supply_trades else _queries(text)
        unknown_item = unlisted_product(text) if not plan.primary and plan.kind == "product_store" else None
        if not plan.primary and not unknown_item:
            return NearbyResult(status="unsupported_query", kind=plan.kind)
        if not self.enabled:
            return NearbyResult(status="unconfigured", kind=plan.kind, errors=["kakao_unconfigured"])
        location = await self._center(payload, location_text, session)
        result = NearbyResult(status="location_required", kind=plan.kind)
        if location is None:
            return result
        saved_radius = (await UserContextService(session).saved_search_radius()
                        if session and not (payload.radius_m or location.radius) and (location.coordinates or location.area) else None)
        result.radius_source = ("request" if payload.radius_m else "location" if location.radius else
                                "account" if saved_radius else "default")
        requested_radius = payload.radius_m or location.radius or saved_radius or self._default_radius
        radius = min(requested_radius, KAKAO_MAX_RADIUS_M)
        result.requested_radius_m = requested_radius
        result.radius_m = radius
        result.area, result.location_source = location.area, location.source
        point = location.coordinates
        if point is None and location.area:
            try:
                point = await self._kakao.geocode_region(location.area)
            except ApiError as error:
                result.status = "unavailable"
                result.errors.append(error.detail.code)
                return result
        if point is None:
            return result
        if unknown_item:
            try:
                check_search_privacy(text)
            except ApiError:
                result.status = "unsupported_query"
                result.errors.append("private_product_query")
                return result
            plan = _product_plan(await classify_retail_trades(self._ollama, unknown_item) if self._ollama else (), classified=True)
            if not plan.primary:
                result.status = "unsupported_query"
                result.errors.append("retail_trade_unconfirmed")
                return result
        result.trade_basis = ("model_classified" if plan.classified else "catalog") if plan.kind == "product_store" else None
        matches: dict[str, tuple[str, int, NearbyPlace]] = {}

        async def collect(entries: tuple[tuple[str, str], ...]) -> None:
            result.queries.extend(query for query, _ in entries)
            batches = await asyncio.gather(*(self._lookup(query, point, radius) for query, _ in entries), return_exceptions=True)
            for (query, trade), batch in zip(entries, batches, strict=True):
                if isinstance(batch, ApiError):
                    result.errors.append(batch.detail.code)
                elif isinstance(batch, BaseException):
                    raise batch
                else:
                    for identity, place in batch:
                        if (matching := _match(place, plan, trade)) is None:
                            continue
                        key, score = matching
                        if (plan.explicit and trade == "mart" and query != "대형마트"
                                and query.replace(" ", "") not in place.name.replace(" ", "")):
                            continue
                        place = place.model_copy(update={"store_type": RETAIL_TRADES[key].label if key else None,
                                                         "product_availability": "unverified" if plan.kind == "product_store" else None})
                        if identity not in matches or score > matches[identity][1]:
                            matches[identity] = (key, score, place)

        await collect(plan.primary)
        # A successful but empty lookup gets one bounded retry, at the same center and radius.
        if plan.kind == "repair_service" and len(plan.primary) == 1 and not matches and not result.errors:
            alternatives = SERVICE_ALTERNATIVES.get(plan.primary[0][0], ())
            if alternatives:
                await collect(tuple((term, "") for term in alternatives))
        represented = {key for key, _, _ in matches.values()}
        if plan.kind == "product_store" and not plan.explicit:
            alternatives = tuple((query, key) for key in plan.trades if key not in represented
                                 if (query := RETAIL_TRADES[key].alternate) and query not in result.queries)
            await collect(alternatives[:max(0, min(2, _MAX_QUERIES - len(result.queries)))])
        result.places = _rank_places(matches, plan)
        result.status = ("partial" if result.errors else "success") if result.places else (
            "unavailable" if len(result.errors) == len(result.queries) else "no_results"
        )
        few_products = plan.kind == "product_store" and bool(result.places) and (len(result.places) < 3 or
                       len({place.store_type for place in result.places}) < min(2, len(plan.trades)))
        result.radius_expansion_suggested = (result.status == "no_results" or few_products) and radius < KAKAO_MAX_RADIUS_M
        notices = []
        if plan.kind == "product_store" and result.places:
            notices.append(_STORE_NOTICE)
        if radius < requested_radius:
            notices.append(f"카카오 지역검색에서 지원하는 최대 반경 {radius / 1000:g}km로 조회했습니다.")
        if result.radius_expansion_suggested:
            notices.append("더 많은 후보가 필요하시면 검색 반경을 넓혀 다시 찾아볼 수 있습니다.")
        result.notice = " ".join(notices) or None
        return result


def nearby_answer(result: NearbyResult) -> str:
    if result.status == "location_required":
        if result.location_source == "home":
            return "선택한 집의 지도 위치를 등록하거나 위치가 등록된 집을 선택해 주세요."
        return "주변 업체를 검색할 지역이나 위치를 선택해 주세요. 현재 위치는 사용에 동의한 경우에 사용할 수 있습니다."
    if result.status == "unsupported_query":
        return "찾을 부품이나 업체 업종을 구체적으로 알려 주세요. 예를 들어 철물점이나 샤워기 호스를 검색할 수 있습니다."
    if result.status in {"unconfigured", "unavailable"}:
        return result.notice or "카카오 지역검색 결과를 현재 확인할 수 없습니다."
    if not result.places:
        return " ".join(filter(None, ("설정한 반경에서 요청 업종에 맞는 업체를 찾지 못했습니다.", result.notice)))
    title = {"product_store": "구매 가능성이 있는 주변 판매점", "repair_service": "주변 수리업체"}.get(result.kind, "주변 업체")
    lines = [f"### {title}"]
    for place in result.places[:5]:
        distance = f"{place.distance_m}m" if place.distance_m < 1000 else f"{place.distance_m / 1000:.1f}km"
        lines.append("- " + " · ".join(part for part in (place.name, place.store_type, distance, place.address) if part))
    lines.append("거리는 기준 위치에서 잰 직선거리입니다. 영업 여부는 방문 전에 확인해 주세요.")
    if result.notice:
        lines.append(result.notice)
    return "\n".join(lines)
