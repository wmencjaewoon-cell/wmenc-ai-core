import re
from dataclasses import dataclass

from app.errors import ApiError
from app.search_query import validate_public_query


@dataclass(frozen=True, slots=True)
class ProductKind:
    name: str
    aliases: re.Pattern[str]
    compatibility: str


def _kind(name: str, aliases: str, compatibility: str) -> ProductKind:
    return ProductKind(name, re.compile(aliases, re.IGNORECASE), compatibility)


KINDS = (
    _kind("샤워기 호스 고무 패킹", r"(?:샤워\s*(?:기\s*)?호스\s*)?(?:고무\s*(?:패킹|링)|실리콘\s*패킹|오링|O-ring)", "기존 패킹의 안지름·바깥지름·두께와 접합면을 비교하세요."),
    _kind("샤워기 호스", r"샤워\s*(?:기\s*)?(?:호스|줄|코일)|shower hose", "양끝 연결 방식과 나사 규격, 패킹 형식과 필요한 길이를 확인하세요."),
    _kind("싱크대 경첩", r"(?:싱크(?:대)?|씽크(?:대)?|주방|가구|수납장|장롱|댐퍼|유압|컵|씽크대용)\s*(?:문짝\s*)?(?:용\s*)?(?:경첩|힌지)|cabinet hinge", "컵 지름·깊이, 나사 간격, 문짝 덮임 방식과 열림 각도를 비교하세요."),
    _kind("몽키스패너", r"(?:몽키|멍키|몽기)\s*(?:스패[너나]|스페너|스파나|렌치)|(?:조절식|가변)\s*(?:스패너|렌치)|adjustable wrench", "너트 폭과 작업 공간에 맞는 턱 벌림 범위인지 확인하세요."),
    _kind("샤워기 헤드", r"샤워\s*(?:기\s*)?(?:헤드|손잡이)|shower head", "호스 연결 방식과 패킹 구조를 확인하세요."),
    _kind("싱크대 수전", r"(?:싱크(?:대)?|주방)\s*수전", "설치 구멍, 연결 방식, 급수 조건을 제조사 자료로 확인하세요."),
    _kind("세면대 배수 트랩", r"(?:세면대\s*)?(?:배수\s*트랩|P\s*트랩|S\s*트랩)", "배수구 치수, 연결 위치와 트랩 형태를 확인하세요."),
    _kind("배수구 거름망", r"(?:배수구\s*)?거름망|배수구\s*덮개", "배수구에 맞는 외경과 높이를 확인하세요."),
    _kind("수전 에어레이터", r"에어레이터|수전\s*필터", "수전 끝의 결합 방식과 나사 규격을 확인하세요."),
    _kind("가구 손잡이", r"(?:가구|서랍|문짝|수납장|싱크대)\s*(?:문\s*)?손잡이", "기존 고정 나사 간격과 문짝 또는 서랍 두께를 확인하세요."),
    _kind("가구 보호 패드", r"(?:가구\s*)?(?:펠트|완충|미끄럼\s*방지)\s*패드", "부착 면과 필요한 두께를 확인하세요."),
    _kind("십자 드라이버", r"십자\s*드라이버|phillips screwdriver", "나사 머리 홈과 드라이버 끝 크기를 비교하세요."),
    _kind("일자 드라이버", r"일자\s*드라이버|flathead screwdriver", "나사 홈의 폭과 깊이를 확인하세요."),
    _kind("드라이버", r"드라이버|screwdriver", "나사 머리의 홈 모양과 크기를 확인하세요."),
    _kind("육각 렌치", r"육각\s*(?:렌치|키)|앨런\s*키|allen key", "나사 내부 육각 홈의 치수를 확인하세요."),
    _kind("줄자", r"줄자|tape measure", "필요한 측정 범위와 눈금을 확인하세요."),
    _kind("수평계", r"수평계|수평기|spirit level", "작업 공간과 필요한 측정 방향을 확인하세요."),
    _kind("나사", r"목재\s*나사|피스\s*나사|고정\s*나사", "기존 나사의 길이와 지름, 피치·머리 모양을 비교하세요."),
    _kind("타일 줄눈재", r"줄눈재|타일\s*메지", "타일과 줄눈 폭, 사용 환경을 확인하세요."),
    _kind("욕실 실리콘", r"(?:욕실|방수|방균)\s*실리콘|실리콘\s*실란트", "시공 면의 재질 및 사용 환경을 확인하세요."),
)
_SPEC = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,2}|/[1-9]\d?)?\s*(?:mm|cm|m|인치|밀리미터|센티미터|미터|[″\"]|도)(?![a-z가-힣])", re.IGNORECASE)
_BRANDS = re.compile(r"\b(?:blum|hettich|bahco|stanley|knipex|wera|bosch|makita|dewalt)\b|블룸|헤티히|바코|스탠리|크니펙스|세신버팔로|로얄앤코|대림바스|다이소|닥터피엘", re.IGNORECASE)
_PURCHASE = re.compile(r"구매|구입|구매처|판매처|살\s*수|어디(?:에서|서)?\s*사|파는\s*(?:곳|데)|사고\s*싶|\b(?:buy|where to purchase)\b", re.IGNORECASE)
_LOCAL = re.compile(r"근처|주변\s*(?:가게|판매)|동네|오프라인|방문\s*구매")
_BENCH_TOOL = re.compile(r"^\s*손(?:\s*으로)?\s*$")
_TOOL_STORES = ("공구점", "철물점")
_HARDWARE_STORES = ("철물점", "가구 부속 전문점")
_PLUMBING_STORES = ("수도 자재점", "욕실용품점")
_STORE_TYPES = {
    "몽키스패너": _TOOL_STORES, "십자 드라이버": _TOOL_STORES, "일자 드라이버": _TOOL_STORES,
    "드라이버": _TOOL_STORES, "육각 렌치": _TOOL_STORES, "줄자": _TOOL_STORES, "수평계": _TOOL_STORES,
    "샤워기 호스": _PLUMBING_STORES, "샤워기 헤드": _PLUMBING_STORES, "샤워기 호스 고무 패킹": _PLUMBING_STORES,
    "싱크대 수전": _PLUMBING_STORES, "세면대 배수 트랩": _PLUMBING_STORES, "수전 에어레이터": _PLUMBING_STORES,
    "배수구 거름망": ("주방용품점", "수도 자재점"),
    "싱크대 경첩": _HARDWARE_STORES, "가구 손잡이": _HARDWARE_STORES, "가구 보호 패드": _HARDWARE_STORES,
    "나사": ("철물점",),
}


@dataclass(frozen=True, slots=True)
class RetailGroup:
    items: re.Pattern[str]
    primary: tuple[str, ...]
    fallback: tuple[str, ...]
    evidence: re.Pattern[str]


_RETAIL_GROUPS = tuple(RetailGroup(re.compile(items, re.I), primary, fallback, re.compile(evidence))
                       for items, primary, fallback, evidence in (
    (r"샤워\s*(?:기|호스|줄)|수전|수도\s*꼭지|패킹|오링|배수\s*트랩|배수구\s*거름망",
     _PLUMBING_STORES, ("철물점", "배관자재"), r"철물|수도\s*(?:부속|자재)|욕실|위생\s*도기|배관|수전"),
    (r"경첩|힌지|손잡이|도어\s*록|가구\s*(?:보호\s*패드|부속)|나사",
     _HARDWARE_STORES, ("건축철물", "가구 부자재"), r"철물|경첩|도어록|하드웨어|가구\s*(?:부속|부자재)"),
    (r"타일|줄눈재|메지|욕실\s*실리콘|장판|마루|합판|벽지|건축\s*자재|건자재",
     ("타일 매장", "건축자재"), ("건재상", "인테리어 자재"), r"타일|건재|건축\s*자재|건자재|마루|벽지|장판|합판|마감재"),
    (r"전구|등기구|형광등|조명|LED", ("조명 매장", "전기자재"), ("조명가게", "철물점"), r"조명|전기\s*(?:자재|용품)|전구|철물"),
    (r"공구|스패[너나]|렌치|드라이버|줄자|수평계|니퍼|펜치",
     _TOOL_STORES, ("산업용 공구", "공구 철물"), r"공구|철물|산업\s*용품"),
))


def retail_groups(text: str) -> tuple[RetailGroup, ...]:
    return tuple(group for group in _RETAIL_GROUPS if group.items.search(text))


def wants_purchase(text: str) -> bool:
    return bool(_PURCHASE.search(text))


def purchase_is_local(text: str) -> bool:
    return bool(_LOCAL.search(text))


def kinds_in(text: str) -> list[ProductKind]:
    matches = []
    occupied: list[tuple[int, int]] = []
    for kind in KINDS:
        candidate = kind.aliases.search(text)
        if candidate and not any(candidate.start() >= start and candidate.end() <= end for start, end in occupied):
            occupied.append(candidate.span())
            matches.append(kind)
    return matches


def product_kind(item: str, context: str = "") -> ProductKind | None:
    if _BENCH_TOOL.fullmatch(item):
        return None
    matches = kinds_in(item)
    if not matches and re.fullmatch(r"경첩|힌지", item.strip()) and re.search(r"싱크|가구|수납장", context):
        return KINDS[2]
    return next(iter(matches), None)


def verified_item_store_types(item: str) -> tuple[str, ...]:
    """Supply trades for a named item already verified in a repair step."""
    kind = product_kind(item)
    return _STORE_TYPES.get(kind.name, ()) if kind else ()


def product_query(kind: ProductKind, text: str = "") -> str:
    brand = _BRANDS.search(text)
    specs = list(dict.fromkeys(match.group().strip() for match in _SPEC.finditer(text)))[:2]
    context = [brand.group() if brand else "", *specs]
    return validate_public_query(" ".join(filter(None, [kind.name, *context, "구매"])))


def direct_queries(text: str) -> tuple[str, list[tuple[ProductKind, str]]]:
    text = validate_public_query(text)
    if purchase_is_local(text):
        raise ApiError(400, "invalid_product_query", "온라인에서 찾을 공구나 부품의 이름을 입력해 주세요.")
    kinds = kinds_in(text)
    return text, [(kind, product_query(kind, text if len(kinds) == 1 else "")) for kind in kinds]
