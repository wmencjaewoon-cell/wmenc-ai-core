import re
from dataclasses import dataclass, field
from typing import Literal

from app.errors import ApiError
from app.product_catalog import explicit_retail, local_purchase_requested, wants_purchase
from app.search_query import normalize_query
from app.supabase import SupabaseSession, auth_required
from app.user_context import UserContextService, coarse_region
from app.user_schema import LocationInput, LocationSource

_SELF = re.compile(r"(?<![가-힣])(?:내가|제가|나의|본인의|내|제)(?=\s|프로필|계정|정보|동네|역할|위치|대표|사용자|반경)")
_REGION = re.compile(r"대표\s*(?:동네|지역)|(?:내|나의|등록한|저장된|설정된)\s*(?:동네|지역)")
_RADIUS = re.compile(r"(?:검색|동네|설정한)\s*반경|반경이?\s*(?:몇|얼마)")
_PROFILE = re.compile(r"프로필|계정\s*(?:정보|역할)|표시\s*이름|닉네임|사용자\s*(?:ID|아이디)|관리자\s*권한|내\s*(?:정보|이름|역할)", re.IGNORECASE)
_RESTRICTED_FIELD = re.compile(r"이메일|메일\s*주소|상세\s*주소|집\s*주소|전화\s*번호|연락처|정확한\s*좌표|액세스\s*토큰")
_THIRD_PERSON = re.compile(r"다른\s*(?:사용자|회원|사람|계정)|타인|타\s*(?:계정|사용자)")
_COMPANY_DATA = re.compile(
    r"(?:사내|우명\s*건축|회사\s*내부|회사(?:의|가)|당사|귀사|너희\s*회사|비공개).{0,32}"
    r"(?:입찰\s*전략|낙찰\s*내역|실제\s*투찰|투찰\s*금액|입찰\s*자료|공사\s*원가|수익률?|이익률|기밀|내부\s*자료|비공개\s*자료|실제\s*견적|인건비\s*내역)"
    r"|(?:내부|비공개)\s*(?:자료|문서|입찰\s*전략)|(?:실제|우리|회사)\s*투찰\s*금액"
)
_RETAIL = re.compile(r"판매점|판매처|자재\s*상점|가게|매장|파는\s*곳|살\s*곳|구매할\s*곳|수리\s*(?:업체|기사|점)|설비\s*업체|열쇠\s*(?:업체|집)")
_AREA_TOKEN = r"(?:[가-힣][가-힣0-9·]{0,23}(?:특별시|광역시|특별자치시|특별자치도|[시도군구읍면동리역])|서울|부산|대구|인천|대전|광주|경기|제주|세종)"
_NAMED_AREA = re.compile(
    rf"(?<![\w-])(?P<area>{_AREA_TOKEN}(?:\s+{_AREA_TOKEN}){{0,3}})\s*(?:(?:의|에|에서)\s*)?"
    r"(?=주변|근처|인근|가까운|근방|판매점|철물점|공구점|가게|매장|수리\s*업체|설비\s*업체|에서)"
)
_GENERIC_AREAS = {"동네", "지역", "구역", "이동", "기차역", "지하철역", "철도역"}
_LOCATION_EXPLANATION = " 카카오 지역검색이 설정되면 이 위치로 주변 업체를 조회할 수 있습니다."


def named_search_region(question: str) -> str | None:
    match = _NAMED_AREA.search(question)
    if match is None:
        return None
    area = match["area"]
    last_word = area.split()[-1]
    if last_word in _GENERIC_AREAS:
        return None
    return area if last_word.endswith("역") else coarse_region(area)


def is_local_purchase(question: str) -> bool:
    return bool((wants_purchase(question) or explicit_retail(question) or _RETAIL.search(question))
                and (local_purchase_requested(question) or named_search_region(question)))


@dataclass(frozen=True, slots=True)
class ResolvedLocation:
    source: LocationSource | Literal["representative_region"]
    region_name: str | None = None
    coordinates: tuple[float, float] | None = field(default=None, repr=False)
    radius_m: int | None = None


def _request_location(question: str, location: LocationInput | None) -> ResolvedLocation | None:
    candidates = location if isinstance(location, list) else [location] if location is not None else []
    by_source = {item.source: item for item in candidates}
    if named_selection := named_search_region(question):
        selected = by_source.get("selected_region")
        return ResolvedLocation(
            "selected_region", region_name=named_selection, radius_m=selected.radius_m if selected else None,
        )
    for source in ("selected_region", "work_site", "current"):
        item = by_source.get(source)
        if item is not None and (source != "current" or item.consent):
            coordinates = (item.latitude, item.longitude) if item.latitude is not None and item.longitude is not None else None
            return ResolvedLocation(
                item.source, region_name=coarse_region(item.address), coordinates=coordinates, radius_m=item.radius_m,
            )
    return None


async def resolve_location(
    question: str, location: LocationInput | None, session: SupabaseSession | None,
) -> ResolvedLocation | None:
    selected = _request_location(question, location)
    if selected is not None or session is None:
        return selected
    saved = await UserContextService(session).saved_region()
    if saved.region is None or saved.region.region_name is None:
        return None
    return ResolvedLocation("representative_region", region_name=saved.region.region_name, radius_m=saved.radius_m)


def _local_answer(location: ResolvedLocation | None) -> str:
    if location is None:
        return "찾으려는 지역을 선택해 주세요. 로그인 계정의 대표동네도 기준으로 사용할 수 있습니다." + _LOCATION_EXPLANATION
    radius = f" 검색 반경은 {location.radius_m / 1000:g}km입니다." if location.radius_m is not None else ""
    if location.region_name is None and location.coordinates is None:
        return "보내주신 주소의 행정구역을 확인할 수 없습니다. 시·군·구가 포함된 주소나 지도에서 선택한 위치를 보내 주세요." + _LOCATION_EXPLANATION
    labels = {"selected_region": "이번에 선택하신 지역", "work_site": "선택하신 시공 현장", "current": "사용을 허용하신 현재 위치"}
    name = location.region_name or labels[location.source]
    return f"확인한 검색 기준 위치는 {name}입니다." + radius + _LOCATION_EXPLANATION


async def context_answer(
    question: str, location: LocationInput | None, session: SupabaseSession | None, *, allow_local: bool,
    weather: bool = False,
) -> tuple[str, str] | None:
    question = normalize_query(question)
    if _THIRD_PERSON.search(question) and any(pattern.search(question) for pattern in (_REGION, _PROFILE, _RESTRICTED_FIELD)):
        raise ApiError(403, "user_scope_violation", "현재 로그인한 계정의 정보만 조회할 수 있습니다.")
    if _COMPANY_DATA.search(question):
        if session is None:
            raise auth_required()
        raise ApiError(403, "company_access_denied", "이 요청에 필요한 우명건축 사내 권한을 확인할 수 없습니다.")
    if allow_local and is_local_purchase(question):
        return _local_answer(await resolve_location(question, location, session)), "location_context"

    self_reference = bool(_SELF.search(question))
    region = not weather and bool(_REGION.search(question) and (self_reference or re.search(r"어디|등록한|저장된|조회|보여", question)))
    radius = bool(_RADIUS.search(question) and (self_reference or re.search(r"몇|얼마|설정된", question)))
    profile = bool(self_reference and _PROFILE.search(question))
    private_detail = bool(self_reference and _RESTRICTED_FIELD.search(question))
    if not (region or radius or profile or private_detail):
        return None
    if session is None:
        raise auth_required()
    if private_detail:
        raise ApiError(403, "personal_field_unavailable", "이 채팅에서 조회할 수 있는 범위는 표시 이름, 마켓 역할과 대표동네입니다.")

    service = UserContextService(session)
    if profile and not (region or radius):
        details = await service.profile()
        name = re.sub(r"([\\`*_\[\]<>])", r"\\\1", details.display_name) if details.display_name else "미설정"
        return f"표시 이름은 {name}입니다. 마켓 역할은 {details.role or '미확인'}입니다.", "user_context"

    saved = await service.saved_region()
    if radius and not region:
        answer = f"저장된 검색 반경은 {saved.radius_m / 1000:g}km입니다." if saved.radius_m is not None else "저장된 검색 반경을 확인할 수 없습니다."
        return answer, "user_context"
    if saved.region is None:
        return "등록된 대표동네가 없습니다. 인테리어마켓에서 동네를 등록해 주세요.", "user_context"
    if saved.region.region_name is None:
        return "등록된 대표동네의 행정구역 이름을 확인할 수 없습니다.", "user_context"
    answer = f"등록된 대표동네는 {saved.region.region_name}입니다."
    if saved.radius_m is not None:
        answer += f" 저장된 검색 반경은 {saved.radius_m / 1000:g}km입니다."
    return answer, "user_context"
