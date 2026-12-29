import re
from dataclasses import dataclass, replace
from decimal import Decimal

from app.errors import ApiError
from app.product_merchants import MERCHANTS, requested_merchant
from app.search_query import validate_public_query


@dataclass(frozen=True, slots=True)
class ProductKind:
    name: str
    aliases: re.Pattern[str]
    compatibility: str
    index_hint: str = ""
    index_alias: str = ""
    subject_head: str = ""


def _kind(name: str, aliases: str, compatibility: str, index_hint: str = "", *, index_alias: str = "") -> ProductKind:
    return ProductKind(name, re.compile(aliases, re.IGNORECASE), compatibility, index_hint, index_alias)


KINDS = (
    _kind("샤워기 호스 고무 패킹", r"(?:샤워\s*(?:기\s*)?호스\s*)?(?:고무\s*(?:패킹|링)|실리콘\s*패킹|오링|O-ring)", "기존 패킹의 안지름·바깥지름·두께와 접합면을 비교하세요."),
    _kind("샤워기 호스", r"샤워\s*(?:기\s*)?(?:호스|호수|줄|코일)|shower hose|욕실\s*(?:용\s*)?(?:메탈|PVC)\s*호스",
          "양끝 연결 방식과 나사 규격, 패킹 형식과 필요한 길이를 확인하세요.", index_alias="샤워호스"),
    _kind("싱크대 경첩", r"(?:싱크(?:대)?|씽크(?:대)?|주방|가구|수납장|장롱|댐퍼|유압|컵|씽크대용)\s*(?:문짝\s*)?(?:용\s*)?(?:경첩|힌지)|cabinet hinge", "컵 지름·깊이, 나사 간격, 문짝 덮임 방식과 열림 각도를 비교하세요."),
    _kind("몽키스패너", r"(?:몽키|멍키|몽기)\s*(?:스패[너나]|스페너|스파나|렌치)|(?:조절식|가변)\s*(?:스패너|렌치)|adjustable wrench", "너트 폭과 작업 공간에 맞는 턱 벌림 범위인지 확인하세요."),
    _kind("샤워기 헤드", r"샤워\s*(?:기\s*)?(?:헤드|손잡이)|shower head", "호스 연결 방식과 패킹 구조를 확인하세요."),
    _kind("싱크대 수전", r"(?:[싱씽]크(?:대)?|주방)\s*(?:용\s*)?(?:원홀\s*)?(?:수전|수도\s*꼭지)|kitchen faucet",
          "설치 구멍, 연결 방식, 급수 조건을 제조사 자료로 확인하세요.", index_alias="주방수전"),
    _kind("세면대 배수 트랩", r"(?:세면대\s*)?(?:배수\s*트랩|P\s*트랩|S\s*트랩)", "배수구 치수, 연결 위치와 트랩 형태를 확인하세요."),
    _kind("배수구 거름망", r"(?:배수구\s*)?거름망|배수구\s*덮개", "배수구에 맞는 외경과 높이를 확인하세요."),
    _kind("수전 에어레이터", r"에어레이터|수전\s*필터", "수전 끝의 결합 방식과 나사 규격을 확인하세요."),
    _kind("가구 손잡이", r"(?:가구|서랍|문짝|수납장|싱크대)\s*(?:문\s*)?손잡이", "기존 고정 나사 간격과 문짝 또는 서랍 두께를 확인하세요."),
    _kind("가구 보호 패드", r"(?:가구\s*)?(?:펠트|완충|미끄럼\s*방지)\s*패드", "부착 면과 필요한 두께를 확인하세요."),
    _kind("전동드릴", r"(?:충전(?:식)?|무선|전동|전기|해머|임팩트?)\s*(?:드릴|드라이버)|cordless drill", "전압, 척 규격과 배터리 포함 여부를 확인하세요."),
    _kind("십자 드라이버", r"십자\s*드라이버|phillips screwdriver", "나사 머리 홈과 드라이버 끝 크기를 비교하세요."),
    _kind("일자 드라이버", r"일자\s*드라이버|flathead screwdriver", "나사 홈의 폭과 깊이를 확인하세요."),
    _kind("드라이버", r"드라이버|screwdriver", "나사 머리의 홈 모양과 크기를 확인하세요."),
    _kind("육각 렌치", r"육각\s*(?:렌치|키)|앨런\s*키|allen key", "나사 내부 육각 홈의 치수를 확인하세요."),
    _kind("줄자", r"줄자|tape measure", "필요한 측정 범위와 눈금을 확인하세요."),
    _kind("수평계", r"수평계|수평기|spirit level", "작업 공간과 필요한 측정 방향을 확인하세요."),
    _kind("나사", r"목재\s*나사|피스\s*나사|고정\s*나사", "기존 나사의 길이와 지름, 피치·머리 모양을 비교하세요."),
    _kind("타일 줄눈재", r"줄눈재|타일\s*메지", "타일과 줄눈 폭, 사용 환경을 확인하세요."),
    _kind("욕실 실리콘", r"(?:욕실|방수|방균)\s*실리콘|실리콘\s*실란트", "시공 면의 재질 및 사용 환경을 확인하세요."),
    _kind("방문 손잡이", r"(?:실내\s*)?(?:방문|문)\s*손잡이|방문(?:용)?\s*(?:레버|문고리)|door lever",
          "문 두께, 타공 위치, 손잡이 방향과 래치 규격을 제조사 자료와 비교하세요.", index_alias="방문손잡이"),
    _kind("LED 전구", r"(?:LED|엘이디)\s*(?:볼\s*)?(?:전구|램프)|LED\s*(?:light\s*)?bulb",
          "소켓, 정격, 전력 및 색온도를 제품 설명서에서 확인하세요.", index_alias="LED전구"),
    _kind("전구", r"전구|light bulb", "등기구 제조사가 허용한 소켓, 정격, 광원 종류와 전력 범위를 제품 설명서로 확인하세요."),
    _kind("욕실 환풍기", r"(?:욕실|화장실)\s*(?:용\s*)?(?:환풍기|배기팬)|bathroom exhaust fan",
          "타공 치수, 덕트 지름, 전원과 설치 방식을 제조사 자료에서 확인하세요.", index_alias="욕실환풍기"),
    _kind("경첩", r"경첩|경칩|정첩|장석|힌지|hinge", "설치 대상, 고정 치수와 열림 방식을 확인하세요."),
    _kind("실리콘", r"실리콘\s*(?:실란트|코킹|접착제)|(?:방수|방균|창틀|욕실|내열|다목적|무초산)\s*(?:용\s*)?실리콘"
          r"|실란트|실리콘(?!\s*[가-힣A-Za-z])|\bsilicone\b", "기재, 방수 여부 및 용도를 제조사 자료에서 확인하세요.", "실란트"),
    _kind("타일", r"(?<!스)타일|\btiles?\b", "치수, 재질, 시공 위치와 한 상자당 시공 면적을 확인하세요.", "인테리어"),
    _kind("페인트", r"페인트|도료|\bpaint\b", "실내외 용도, 바탕면, 색상 및 도포 면적을 제품 설명서에서 확인하세요.", "건축용"),
)
_SPEC = re.compile(
    r"(?<![\d.])\d{1,4}(?:\.\d{1,2})?\s*(?:mm|cm|m)?\s*[x×]\s*\d{1,4}(?:\.\d{1,2})?\s*(?:mm|cm|m)(?![a-z0-9])"
    r"|(?<![\d.])\d{1,4}(?:\.\d{1,2}|/[1-9]\d?)?\s*(?:cmh|mm|cm|m|인치|밀리미터|센티미터|미터|[″\"]|도|ml|w|v|l)"
    r"(?=$|[^a-z가-힣]|짜리|용|급|형|로|만|인|의|을|를|까지|예요)"
    r"|(?<![a-z0-9])(?:e\d{2}|gu\d{1,2}(?:\.\d)?|gx\d{2}|g\s*\d/\d)(?![a-z0-9])", re.IGNORECASE,
)
_MODEL = re.compile(r"(?<![\w-])(?:[a-z]{2,}(?:[-_][a-z]+)?[-_]?\d[a-z0-9]*|[a-z]\d[-_]\d[a-z0-9]*)"
                    r"(?:[-_][a-z0-9]+)*(?![\w-])", re.I | re.ASCII)
_SPEC_CODE = re.compile(r"(?:e|gu|gx|led|ip)\d{1,4}(?:[wv])?", re.I)
_BRANDS = re.compile(
    r"\b(?:blum|hettich|bahco|stanley|knipex|wera|bosch|makita|dewalt|philips|philips hue|osram|kcc|dowsil)\b"
    r"|블룸|헤티히|바코|스탠리|크니펙스|세신버팔로|로얄앤코|대림바스|다이소|닥터피엘"
    r"|디월트|보쉬|마끼다|필립스|오스람|제일바스|힘펠|비츠온|노루(?:표|페인트)|삼화페인트", re.I,
)
_QUALIFIERS = re.compile(
    r"(?<![A-Za-z])PVC(?![A-Za-z])|스테인리스|스테인레스|스텐|메탈|알루미늄|포세린|세라믹|"
    r"수성|유성|방균|외벽용|실내용|목재용|원홀|투홀|천장형|벽부형|충전식|유선|무선", re.I,
)
_BRAND_ALIASES = {
    "보쉬": "bosch", "마끼다": "makita", "디월트": "dewalt", "필립스": "philips",
    "오스람": "osram", "헤티히": "hettich", "블룸": "blum", "스탠리": "stanley",
    "바코": "bahco", "크니펙스": "knipex", "노루표": "노루페인트",
}


def indexed_brand_matches(brand: str, evidence: str) -> bool:
    brand = brand.casefold()
    canonical = _BRAND_ALIASES.get(brand, brand)
    return any(choice in evidence.casefold() for choice in (
        brand, canonical, *(alias for alias, name in _BRAND_ALIASES.items() if name == canonical),
    ))
_CHEAP = re.compile(r"저렴|싼\s*(?:것|제품|상품|거|건|게)|최저가|가격\s*(?:낮은|순|오름차순)")
_PRICE_FOLLOWUP = re.compile(r"^(?:(?:그럼|그러면|그중|이 중|좀)\s*)?(?:더\s*)?(?:저렴한|가격이\s*낮은|싼|최저가)\s*(?:제품|상품|거|건|게|것|후보)?\s*(?:은|는|도|있어|있나요|찾아\s*줘|알려\s*줘)?[.?!\s]*$")
_REFINEMENT_TAIL = re.compile(r"(?:(?:에서도|에서|쪽에서도|으로도?|짜리|급|형|규격|길이|인|로|도|만|몰|다시|더|상품|제품|구매처|것|거|은|는)\s*)*"
                              r"(?:찾아|보여|검색해?|알려|추천해?|부탁)?\s*(?:줘|주세요|줘요|주실래요|볼래|있어(?:요)?)?[.?!\s]*")
_PURCHASE = re.compile(r"구매|구입|판매처|살\s*수|어디(?:에서|서)?\s*사|(?:파는|판매\s*하는)\s*(?:곳|데|가게|매장)"
                       r"|사고\s*싶|\b(?:buy|where to purchase)\b", re.IGNORECASE)
_PAST = re.compile(r"(?:^|\s)전에|이전|예전|저번|지난\s*번|아까|그때|방금|앞서|기억|"
                   r"(?:이었|였|했)(?:지|나|어|었|더라|냐|던|는지)|(?:하|사)려던")
_PAST_PRODUCT = re.compile(r"구매|구입|주문|판매처|쇼핑몰|사려고|사려던|상품|제품")
_PAST_LOOKUP = re.compile(
    r"찾(?:았|앗|아\s*던|던|은)|(?:물어|알아|찾아|여쭤)\s*(?:봤|봣|보았|본|보던)|물었|묻던|"
    r"(?:검색|추천|문의|질문|요청)\s*(?:했|햇|하던|했던|한)|골랐|말했|얘기했"
)
_PRODUCT_ATTRIBUTE = re.compile(
    r"길이|크기|사이즈|규격|용량|치수|모델|전력|전압|와트|몇\s*(?:[a-z]+|미터|센티|밀리|인치|리터|볼트|각)", re.I,
)
_RECALL_STORE = re.compile(r"어디|어느\s*(?:곳|몰|사이트)|구매처|판매처|쇼핑몰|(?:려던|했던|찾던|하려고\s*한)\s*곳")
_RECALL_FIELD = re.compile(r"어느|곳|몇|얼마|뭐|무엇|기억|했지")
_REPEAT = re.compile(r"(?:(?:그럼|그거|이거)\s*)?(?:(?:같은|기존|이전|그)\s*조건(?:으로)?\s*(?:다시\s*)?|한\s*번\s*더\s*|다시\s*)"
                     r"(?:찾아|검색해?|보여|추천해?)\s*(?:줘|줘요|주세요|줄래요?)?[.!?\s]*")
_LOOKUP = re.compile(r"(?:찾아|검색\s*해?|추천\s*해?|골라|비교해)\s*(?:서|보고)?\s*(?:알려|보여)?\s*"
                     r"(?:줘(?:요)?|주세요|봐(?:요)?|줄래(?:요)?|주실래요|주고|주면서|부탁해(?:요)?)?(?=[\s.!?,;]|$)")
_INFO_OBJECT = re.compile(
    r"(?:사진|이미지|동영상|영상|그림|모양|생김새|설명서|매뉴얼|보증서|도면|홈페이지|사이트|정보|정의|뜻|원인|"
    r"수리법|방법|장\s*단점|차이|설치\s*조건|교체\s*주기|규격|스펙|사양|기준|법령|인증|후기|리뷰|뉴스|트렌드|시공\s*사례)"
    r"\s*(?:(?:을|를|은|는|도|만|이랑|과|와)\s*)?(?:함께\s*|같이\s*)?$"
)
_PRODUCT_DESCRIPTOR = re.compile(r"(?:제품|상품|모델|공구|부품|자재|재료|용품|비품|소모품|장비|가전|가구|조명|공구류|"
                                 r"키트|세트)(?:을|를|은|는|도|만)?\s*$")
_GENERIC_ITEM = re.compile(r"\b(?:관련|필요한|적합한|저렴한|가성비\s*(?:좋은)?|싼)\s+|\s+(?:제품|상품|자재|재료|용품)(?:을|를)?$")
_SIZE_SQUARE = re.compile(r"(?<![\w.,])([1-9][0-9]{1,3})\s*각(?=$|[^\w]|짜리|으로|로|급)")
_PRICE_CONDITION = re.compile(r"(?<![\d.,])([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,9}(?:\.[0-9]{1,2})?)\s*([만천]?)\s*원\s*"
                              r"(이하|미만|이내|이상|초과|까지)")
_ONLINE_MARKETPLACES = {"coupang", "naver", "gmarket", "auction", "11st", "danawa"}
_LOCAL = re.compile(r"주변|근처|인근|가까운|근방|동네|오프라인|방문\s*(?:구매|구입)")
_ONLINE = re.compile(r"온라인|온\s*[·ㆍ/–]?\s*오프라인|인터넷\s*(?:구매|구입|주문|판매)|쇼핑몰|택배|배송\s*(?:구매|주문)|\bonline\b", re.I)
_AFTER_CHANNEL = re.compile(r"^\s*(?:구매처|판매처|상품|구매)?\s*(?:은|는|을|를)?\s*(?:제외|빼고|없이|말고|아니)", re.I)
_ONLINE_ONLY = re.compile(r"온라인\s*(?:(?:으로|에서)\s*)?만(?:\s|$)")
_ITEM_PREFIX = re.compile(r"^.*?(?:주변|근처|인근|근방|가까운)\s*(?:에(?:서)?\s+)?")
_ITEM_CHANNEL = re.compile(r"온라인\s*(?:및|과|하고|또는)?\s*오프라인|온라인|오프라인|인터넷|(?:를|을)(?=\s|$)")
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
class RetailTrade:
    label: str
    query: str
    evidence: re.Pattern[str]
    alternate: str | None


# Classification and Kakao matching share these entries. Market uses the verified item mapping above.
RETAIL_TRADES = {
    key: RetailTrade(label, query, re.compile(evidence, re.I), alternate)
    for key, label, query, evidence, alternate in (
        ("bath", "욕실용품점", "욕실용품점", r"욕실\s*(?:용품|자재|매장)|위생\s*도기|수전\s*(?:판매|전문)|대림\s*바스|로얄앤코", "위생도기"),
        ("plumbing", "수도·배관자재점", "수도 자재점", r"수도\s*(?:부속|자재)|배관\s*(?:부속|자재)|배관재", "배관자재"),
        ("lighting", "조명 전문점", "조명 매장", r"조명|전구|램프|라이팅", "조명가게"),
        ("electrical", "전기자재점", "전기자재", r"전기\s*(?:자재|재료|용품)|전재료", "전기용품점"),
        ("door", "도어 부속 판매점", "도어 부속", r"도어\s*(?:부속|하드웨어)|도어록|문\s*손잡이|열쇠", "열쇠 도어록"),
        ("furniture", "가구 부속 전문점", "가구 부속 전문점", r"가구\s*(?:부속|부자재|자재)|경첩|힌지", "가구 자재"),
        ("tile", "타일 전문점", "타일 매장", r"타일|줄눈재", "타일 자재"),
        ("finish", "인테리어 자재점", "인테리어 자재", r"인테리어\s*(?:자재|재료)|마감재|마루|벽지|장판|도배\s*자재", "마감재 매장"),
        ("materials", "건축자재점", "건축자재", r"건재|건축\s*자재|건자재|목재|합판", "건재상"),
        ("tools", "공구점", "공구점", r"공구|산업\s*용품", "산업용 공구"),
        ("hardware", "철물점", "철물점", r"철물", "건축철물"),
        ("daiso", "다이소", "다이소", r"다이소", None),
        ("home_center", "홈센터", "홈센터", r"홈\s*센터|홈\s*임프루브먼트|홈디포|레로이\s*멀린|빌드\s*센터", "DIY 자재 매장"),
        ("household", "생활용품점", "생활용품점", r"(?:생활|가정|주방|잡화)\s*(?:용품|잡화)|생활\s*잡화점", "생활잡화"),
        ("mart", "대형마트", "대형마트", r"대형\s*마트|할인점|이마트(?!\s*(?:에브리데이|24))|홈플러스(?!\s*익스프레스)|롯데\s*마트|코스트코|트레이더스|하나로\s*마트", None),
        ("paint", "페인트·도료점", "페인트 매장", r"페인트|도료", "도료 판매점"),
        ("garden", "원예용품점", "원예용품", r"원예|농자재|정원\s*용품", "정원용품점"),
        ("stationery", "문구점", "문구점", r"문구|사무\s*용품", None),
        ("electronics", "전자용품점", "전자용품점", r"전자\s*(?:자재|부품|용품)|컴퓨터\s*(?:부품|용품)", "전자부품"),
        ("pet", "반려동물용품점", "반려동물용품점", r"(?:반려동물|애완|반려견)\s*용품|펫\s*(?:용품|샵|숍)", "펫용품"),
    )
}

_RETAIL_GROUPS = tuple((re.compile(items, re.I), keys.split()) for items, keys in (
    (r"샤워\s*(?:기\s*)?(?:호스|줄|코일|헤드|기)|shower\s*(?:hose|head)",
     "bath plumbing hardware daiso household mart home_center"),
    (r"수전|수도\s*꼭지|패킹|오링|배수\s*트랩|배수구\s*거름망", "plumbing bath hardware"),
    (r"경첩|힌지|가구\s*(?:손잡이|보호\s*패드|부속)|고정\s*나사", "furniture hardware"),
    (r"(?:방문|실내\s*문|(?<![가-힣])문)\s*손잡이|도어\s*록|건축\s*철물", "hardware door"),
    (r"전구|형광등|등기구|조명|전등|LED\s*램프|light bulb", "lighting electrical hardware daiso mart"),
    (r"공구|스패[너나]|렌치|드라이버|줄자|수평계|니퍼|펜치", "tools hardware daiso household home_center"),
    (r"타일|줄눈재|메지", "tile materials finish"),
    (r"장판|마루|합판|벽지|건축\s*자재|건자재|욕실\s*실리콘", "materials finish"),
    (r"페인트|도료", "paint materials"),
))
_STORE_REQUESTS = tuple((re.compile(pattern), key, query) for pattern, key, query in (
    (r"다이소", "daiso", "다이소"), (r"홈\s*센터", "home_center", "홈센터"),
    (r"대형\s*마트|이마트(?:\s*트레이더스)?|홈플러스|롯데\s*마트|코스트코|하나로\s*마트", "mart", ""),
    (r"철물점|건축\s*철물점", "hardware", ""), (r"공구점", "tools", "공구점"),
    (r"생활\s*용품점", "household", "생활용품점"), (r"수도\s*자재점|배관\s*자재점", "plumbing", ""),
    (r"욕실\s*용품점", "bath", "욕실용품점"), (r"타일\s*(?:매장|전문점)", "tile", "타일 매장"),
    (r"조명\s*(?:매장|전문점)", "lighting", "조명 매장"), (r"전기\s*자재점", "electrical", "전기자재"),
    (r"가구\s*(?:부속|자재)\s*(?:점|전문점)", "furniture", "가구 부속 전문점"),
    (r"건축\s*자재점", "materials", "건축자재"), (r"열쇠집|도어\s*부속\s*(?:점|판매점)", "door", ""),
))


def retail_trades(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(key for items, keys in _RETAIL_GROUPS if items.search(text) for key in keys))


def explicit_retail(text: str) -> tuple[tuple[str, str], ...]:
    stores = []
    for pattern, key, query in _STORE_REQUESTS:
        stores.extend((match.start(), key, query or match.group()) for match in pattern.finditer(text))
    return tuple(dict.fromkeys((key, query) for _, key, query in sorted(stores)))


def product_recall(text: str) -> bool:
    """A question about an earlier choice, without a new lookup instruction."""
    # Reported speech describes the earlier request. Keep any separate new imperative.
    text = re.sub(r"(?:찾아|검색해)\s*(?:달라(?:고|구)|줘라고)", "찾았던", text)
    lookup = _PAST_LOOKUP.search(text)
    if not (lookup or _PAST.search(text)):
        return False
    if (_LOOKUP.search(text) or _LOCAL.search(text)
            or re.search(r"지금|현재|최신|요즘|새로|비교해|주문해|구매해|해야\s*(?:해|하|할)", text)):
        return False
    shopping_lookup = lookup and lookup[0].startswith(("찾", "검색", "추천", "골랐"))
    if _PRODUCT_ATTRIBUTE.search(text) and (shopping_lookup or kinds_in(text)):
        return True
    return bool(_PAST_PRODUCT.search(text) and (_RECALL_STORE.search(text) or _RECALL_FIELD.search(text)
                                                or _PRODUCT_ATTRIBUTE.search(text)))


def recall_field(text: str) -> str:
    if _RECALL_STORE.search(text):
        return "merchant"
    if re.search(r"길이|몇\s*(?:mm|cm|m(?!l)|미터|센티|밀리미터|인치)", text, re.I):
        return "length"
    if re.search(r"와트|전력|몇\s*w", text, re.I):
        return "wattage"
    if re.search(r"용량|리터|몇\s*(?:ml|l)", text, re.I):
        return "capacity"
    if re.search(r"전압|볼트|몇\s*v", text, re.I):
        return "voltage"
    return "specification" if _PRODUCT_ATTRIBUTE.search(text) else "product"


def repeat_lookup(text: str) -> bool:
    return bool(_REPEAT.fullmatch(text))


def wants_purchase(text: str) -> bool:
    if product_recall(text):
        return False
    if _PURCHASE.search(text):
        return True
    subject = _lookup_subject(text)
    return bool(subject and not is_product_refinement(text) and (
        kinds_in(subject) or retail_trades(subject) or _PRODUCT_DESCRIPTOR.search(subject)
        or (specifications_in(subject) or online_purchase_requested(text) or requested_merchant(text)) and _item_phrase(subject)
    ))


def purchase_is_local(text: str) -> bool:
    return local_purchase_requested(text) and not online_purchase_requested(text)


def local_purchase_requested(text: str) -> bool:
    return not _ONLINE_ONLY.search(text) and any(
        not _AFTER_CHANNEL.match(text[match.end():]) for match in _LOCAL.finditer(text)
    )


def online_purchase_requested(text: str) -> bool:
    if product_recall(text):
        return False
    if any(not _AFTER_CHANNEL.match(text[match.end():]) for match in _ONLINE.finditer(text)):
        return True
    merchant = requested_merchant(text)
    if merchant in _ONLINE_MARKETPLACES:
        return any(not _AFTER_CHANNEL.match(text[match.end():]) for match in MERCHANTS[merchant].aliases.finditer(text))
    return False


def _lookup_subject(text: str) -> str:
    for match in _LOOKUP.finditer(text):
        subject = text[:match.start()].strip(" ,.!?")
        if subject and not _INFO_OBJECT.search(subject):
            return subject
    return ""


def _item_phrase(subject: str, *, strip_descriptors: bool = True) -> str | None:
    if merchant := requested_merchant(subject):
        subject = re.sub(MERCHANTS[merchant].aliases.pattern + r"\s*(?:에서도|에서|으로도?|만)?", " ", subject, flags=re.I)
    subject = _SPEC.sub(" ", _SIZE_SQUARE.sub(" ", _PRICE_CONDITION.sub(" ", subject)))
    subject = re.sub(r"\s+", " ", _ITEM_CHANNEL.sub(" ", subject)).strip(" ,.!?")
    if strip_descriptors:
        subject = _GENERIC_ITEM.sub("", subject).strip()
    return subject if re.fullmatch(r"[가-힣A-Za-z0-9][가-힣A-Za-z0-9 -]{1,47}", subject) else None


def unlisted_product(text: str) -> str | None:
    if not (match := _PURCHASE.search(text)):
        return None
    phrase = _ITEM_PREFIX.sub("", text[:match.start()])
    return _item_phrase(phrase, strip_descriptors=False)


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
    if re.fullmatch(r"경첩|힌지", item.strip()) and re.search(r"싱크|가구|수납장", context):
        return KINDS[2]
    return next(iter(matches), None)


def verified_item_store_types(item: str) -> tuple[str, ...]:
    """Return retail trades for verified repair items."""
    kind = product_kind(item)

    if kind and kind.name in _STORE_TYPES:
        return _STORE_TYPES[kind.name]

    return tuple(
        RETAIL_TRADES[key].label
        for key in (retail_trades(kind.name) if kind else ()) or retail_trades(item)
    )[:4]


def specification_role(spec: str, kind: ProductKind) -> str:
    value = spec.casefold().replace(" ", "")
    if value.startswith(("e", "gu", "gx")):
        return "socket"
    if value.startswith("g"):
        return "thread"
    if value.endswith(("ml", "l")):
        return "capacity"
    if value.endswith("cmh"):
        return "airflow"
    if re.search(r"[x×]\d", value):
        return "dimension_pair"
    if value.endswith(("w", "v", "도")):
        return value[-1]
    if kind.name == "샤워기 호스":
        length = re.fullmatch(r"(\d+(?:\.\d+)?)(mm|cm|m|밀리미터|센티미터|미터)", value)
        if length:
            unit = length[2]
            return "hose_length" if unit in {"m", "미터", "cm", "센티미터"} or Decimal(length[1]) >= 500 else "connection"
        return "connection"
    return "dimension"


def specifications_in(text: str) -> tuple[str, ...]:
    text = _SIZE_SQUARE.sub(lambda match: f"{match[1]}x{match[1]}mm", text)
    return tuple(dict.fromkeys(match.group().strip() for match in _SPEC.finditer(text)))


def product_model_codes(text: str) -> set[str]:
    return {code.casefold().replace("-", "").replace("_", "")
            for code in _MODEL.findall(text) if not _SPEC_CODE.fullmatch(code)}


def price_bounds(text: str) -> tuple[int | None, int | None]:
    lower, upper = [], []
    for match in _PRICE_CONDITION.finditer(text):
        amount = Decimal(match[1].replace(",", "")) * {"만": 10000, "천": 1000, "": 1}[match[2]]
        whole = int(amount)
        if match[3] in {"이상", "초과"}:
            lower.append(whole + int(match[3] == "초과" or amount != whole))
        else:
            upper.append(whole - int(match[3] == "미만" and amount == whole))
    return max(lower, default=None), min(upper, default=None)


@dataclass(frozen=True, slots=True)
class ProductCriteria:
    kind: ProductKind
    brand: str = ""
    specs: tuple[str, ...] = ()
    merchant: str | None = None
    price_order: bool = False
    qualifiers: tuple[str, ...] = ()
    minimum_price: int | None = None
    maximum_price: int | None = None

    @property
    def terms(self) -> str:
        return validate_public_query(" ".join(filter(None, (self.kind.name, self.brand, *self.specs, *self.qualifiers))))

    @property
    def query(self) -> str:
        return f"{self.terms} 구매"

    @property
    def index_terms(self) -> str:
        return " ".join(filter(None, (self.terms, self.kind.index_hint if not self.qualifiers else "")))

    def price_matches(self, price: int | float | None) -> bool:
        if self.minimum_price is None and self.maximum_price is None:
            return True
        return price is not None and (self.minimum_price is None or price >= self.minimum_price) and (
            self.maximum_price is None or price <= self.maximum_price
        )

    @classmethod
    def from_text(cls, kind: ProductKind, text: str) -> "ProductCriteria":
        merchant = requested_merchant(text)
        brand = next((match.group() for match in _BRANDS.finditer(text)
                      if not (merchant and MERCHANTS[merchant].aliases.fullmatch(match.group()))), "")
        qualifiers = tuple(dict.fromkeys(match.group() for match in _QUALIFIERS.finditer(text)))[:3]
        minimum_price, maximum_price = price_bounds(text)
        return cls(kind, brand, specifications_in(text)[:3], merchant, bool(_CHEAP.search(text)), qualifiers,
                   minimum_price, maximum_price)

    def refine(self, text: str) -> "ProductCriteria":
        updates = ProductCriteria.from_text(self.kind, text)
        new_specs = updates.specs
        changed = {specification_role(spec, self.kind) for spec in new_specs}
        retained = tuple(spec for spec in self.specs if specification_role(spec, self.kind) not in changed)
        return replace(self, specs=(*retained, *new_specs)[:3], merchant=updates.merchant or self.merchant,
                       price_order=self.price_order or updates.price_order,
                       minimum_price=self.minimum_price if updates.minimum_price is None else updates.minimum_price,
                       maximum_price=self.maximum_price if updates.maximum_price is None else updates.maximum_price)


def is_product_refinement(text: str) -> bool:
    if len(text) > 128:
        return False
    if _PRICE_FOLLOWUP.fullmatch(text):
        return True
    remainder = text
    if (merchant := requested_merchant(text)) and (match := MERCHANTS[merchant].aliases.match(text)):
        remainder = text[match.end():]
    for pattern in (_SIZE_SQUARE, _SPEC, _PRICE_CONDITION):
        remainder = pattern.sub("", remainder)
    return remainder != text and bool(_REFINEMENT_TAIL.fullmatch(remainder.strip()))


def product_query(kind: ProductKind, text: str = "") -> str:
    return ProductCriteria.from_text(kind, text).query


def direct_criteria(text: str, *, plain_item: bool = False) -> tuple[str, list[ProductCriteria]]:
    text = validate_public_query(text)
    if purchase_is_local(text):
        raise ApiError(400, "invalid_product_query", "온라인에서 찾을 공구나 부품의 이름을 입력해 주세요.")
    kinds = kinds_in(text)
    if not kinds:
        name = _item_phrase(phrase) if (phrase := unlisted_product(text)) else None
        if not name and (subject := _lookup_subject(text)) and (plain_item or wants_purchase(text)):
            name = _item_phrase(subject)
        if plain_item and not name:
            name = _item_phrase(text)
        if name and not _PRODUCT_DESCRIPTOR.fullmatch(name):
            # Require the subject words without assuming the retailer uses the query's word order.
            *descriptors, head = name.split()
            matches = "".join(rf"(?=.*{re.escape(word)})" for word in descriptors)
            matches += rf"(?=.*{re.escape(head)}(?![A-Za-z가-힣]))"
            kinds = [ProductKind(name, re.compile("^" + matches, re.I), "판매 페이지의 제품 용도와 규격을 확인하세요.",
                                 subject_head=head)]
    if len(kinds) == 1:
        return text, [ProductCriteria.from_text(kinds[0], text)]
    merchant, price_order = requested_merchant(text), bool(_CHEAP.search(text))
    return text, [ProductCriteria(kind, merchant=merchant, price_order=price_order) for kind in kinds]


def part_purchase_condition(item: str, parts: list[str]) -> str | None:
    if (KINDS[0].aliases.search(item) and any(KINDS[1].aliases.search(part) and not KINDS[0].aliases.search(part) for part in parts)):
        return "호스에 맞는 패킹이 포함되거나 내장되어 있으면 추가 구매가 필요 없습니다. 포함되지 않은 경우에만 규격을 확인해 따로 준비하세요."
    return None
