import asyncio
import re
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.as_analysis.targets import TARGETS, mentions_target
from app.errors import ApiError
from app.kakao import KAKAO_MAX_RADIUS_M, KakaoLocalClient
from app.product_catalog import RetailGroup, kinds_in, retail_groups, verified_item_store_types
from app.search_query import normalize_query
from app.supabase import SupabaseSession, auth_required
from app.tool_schema import NearbyPlace, NearbyResult
from app.user_context import UserContextService, coarse_region
from app.user_context_chat import named_search_region
from app.user_schema import LocationInput

_HOME = re.compile(r"(?:우리|내|저희)\s*집|(?:등록|선택|기본)(?:한|된)?\s*집")
_CURRENT = re.compile(r"내\s*(?:주변|근처|인근)|현재\s*위치")
_SERVICE = re.compile(r"수리\s*(?:업체|점|기사)|설비\s*업체|전문\s*업체")
_SUPPLY_CATEGORIES = re.compile(r"철물|건축\s*자재|수도\s*자재|배관\s*자재|공구|욕실\s*용품|가구\s*(?:부속|부자재)|주방\s*용품|열쇠")
_SERVICE_CATEGORIES = re.compile(r"설비|수리|보수|누수|열쇠|인테리어|시공")
_NON_RETAIL = re.compile(r"음식|카페|편의점|버스|역사|주차장|통신|병원|학교|아파트|공인중개사")
_SERVICE_ONLY = re.compile(r"수리|보수|시공|설치|공사업|인테리어업체")
_RETAIL_NAME = re.compile(r"철물|공구|매장|판매|도매|대리점|상사|상회|자재|용품|건재")
_STORE_WORDS = re.compile(r"수도\s*자재점|건축\s*자재점|욕실\s*용품점|열쇠집|타일\s*매장|조명\s*매장")
_MIN_PRODUCT_RESULTS = 3
_PRIMARY_QUERIES = 2
_FALLBACK_QUERIES = 2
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
    primary: tuple[str, ...]
    fallback: tuple[str, ...] = ()
    kind: Literal["retail", "product_store", "repair_service"] = "retail"
    groups: tuple[RetailGroup, ...] = ()


def requests_home(text: str) -> bool:
    return bool(_HOME.search(text))


def _queries(text: str) -> _NearbyPlan:
    if _SERVICE.search(text):
        trades = [target.trade for target in TARGETS if target.trade and mentions_target(text, target)]
        if not trades and re.search(r"수도|배관|수전|배수|욕실|누수|설비", text):
            trades = ["수도설비"]
        if not trades and re.search(r"열쇠|문손잡이|잠금", text):
            trades = ["열쇠 수리"]
        return _NearbyPlan(tuple(dict.fromkeys(trades))[:_PRIMARY_QUERIES], kind="repair_service")
    for shop in ("철물점", "공구점"):
        if shop in text:
            return _NearbyPlan((shop,))
    if groups := retail_groups(text):
        options = dict.fromkeys(query for group in groups for query in group.primary)
        primary = tuple(options)[:_PRIMARY_QUERIES]
        fallbacks = dict.fromkeys(query for group in groups for query in group.fallback if query not in primary)
        return _NearbyPlan(primary, tuple(fallbacks)[:_FALLBACK_QUERIES], "product_store", groups)
    stores = [store for kind in kinds_in(text) for store in verified_item_store_types(kind.name)]
    if stores:
        return _NearbyPlan(tuple(dict.fromkeys(stores))[:_PRIMARY_QUERIES], kind="product_store")
    return _NearbyPlan(tuple(dict.fromkeys(_STORE_WORDS.findall(text)))[:_PRIMARY_QUERIES])


def _relevant(place: NearbyPlace, plan: _NearbyPlan) -> bool:
    leaf = place.category.rsplit(">", 1)[-1]
    if _NON_RETAIL.search(place.category):
        return False
    if plan.kind == "repair_service":
        return bool(_SERVICE_CATEGORIES.search(leaf))
    if _SERVICE_ONLY.search(leaf) and not _RETAIL_NAME.search(place.name):
        return False
    if plan.groups:
        return any(group.evidence.search(leaf) or (group.evidence.search(place.name) and _RETAIL_NAME.search(place.name))
                   for group in plan.groups)
    return bool(_SUPPLY_CATEGORIES.search(leaf) or _SUPPLY_CATEGORIES.search(place.name))


class NearbySearch:
    def __init__(self, kakao: KakaoLocalClient, default_radius: int) -> None:
        self._kakao = kakao
        self._default_radius = default_radius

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
            user = UserContextService(session)
            point = await user.home_coordinates(payload.home_id)
            radius = await user.saved_search_radius() if point and payload.radius_m is None else None
            return _SearchCenter("home", point, radius=radius)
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

    async def search(self, payload: NearbySearchRequest, session: SupabaseSession | None) -> NearbyResult:
        text = normalize_query(payload.query)
        needs_home = payload.scope == "home" or payload.home_id is not None or (payload.scope is None and requests_home(text))
        if needs_home and session is None and named_search_region(text) is None:
            raise auth_required()
        plan = _queries(text)
        if not plan.primary:
            return NearbyResult(status="unsupported_query")
        if not self.enabled:
            return NearbyResult(status="unconfigured", kind=plan.kind, errors=["kakao_unconfigured"])
        location = await self._center(payload, text, session)
        requested_radius = payload.radius_m or (location.radius if location else None) or self._default_radius
        radius = min(requested_radius, KAKAO_MAX_RADIUS_M)
        result = NearbyResult(status="location_required", radius_m=radius, kind=plan.kind,
                              area=location.area if location else None, location_source=location.source if location else None)
        if location is None:
            return result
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
        matches = {}
        for queries in (plan.primary, plan.fallback):
            if not queries or len(matches) >= _MIN_PRODUCT_RESULTS:
                break
            result.queries.extend(queries)
            batches = await asyncio.gather(*(self._kakao.search(query, point, radius) for query in queries), return_exceptions=True)
            for batch in batches:
                if isinstance(batch, ApiError):
                    result.errors.append(batch.detail.code)
                elif isinstance(batch, BaseException):
                    raise batch
                else:
                    for key, place in batch:
                        if _relevant(place, plan):
                            matches.setdefault(key, place)
        result.places = sorted(matches.values(), key=lambda place: place.distance_m)[:8]
        result.status = ("partial" if result.errors else "success") if result.places else (
            "unavailable" if len(result.errors) == len(result.queries) else "no_results"
        )
        few_products = plan.kind == "product_store" and 0 < len(result.places) < _MIN_PRODUCT_RESULTS
        result.radius_expansion_suggested = (result.status == "no_results" or few_products) and radius < KAKAO_MAX_RADIUS_M
        notices = []
        if plan.kind == "product_store" and result.places:
            notices.append("이 품목을 취급할 가능성이 있는 판매점입니다. 방문 전 판매 여부와 재고를 확인해 주세요.")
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
        lines.append(f"- {place.name} · {distance} · {place.address}")
    lines.append("거리는 기준 위치에서 잰 직선거리입니다. 영업 여부는 방문 전에 확인해 주세요.")
    if result.notice:
        lines.append(result.notice)
    return "\n".join(lines)
