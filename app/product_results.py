import re
from collections import Counter
from datetime import datetime, timezone
from fractions import Fraction
from urllib.parse import parse_qsl, unquote, unquote_plus, urlsplit, urlunsplit

from app.product_catalog import ProductCriteria, _BRANDS, indexed_brand_matches, specification_role, specifications_in
from app.product_merchants import MARKET_DETAIL_HOSTS, MERCHANTS, merchant_for_host
from app.product_schema import ProductImageEvidence, ProductResult
from app.search_results import clean_text, public_url, url_key

_MERCHANTS = {
    "coupang.com": "쿠팡", "gmarket.co.kr": "G마켓", "auction.co.kr": "옥션",
    "11st.co.kr": "11번가", "daisomall.co.kr": "다이소몰", "hanssem.com": "한샘몰",
    "danawa.com": "다나와", "misumi-ec.com": "한국미스미", "iroyalbath.com": "로얄앤코",
    "dr-piel.com": "닥터피엘", "bareun-soo.com": "바른생활수", "369shop.co.kr": "369리빙",
    "jojomall.co.kr": "조조몰", "toolnshop.kr": "툴앤샵", "iveranda.com": "아이베란다",
    "chulmin.co.kr": "철물의민족", "metal-corea.com": "철물코리아", "chulmoolstore.co.kr": "철물스토어",
    "navimro.com": "나비엠알오", "smartstore.naver.com": "네이버 스마트스토어", "brand.naver.com": "네이버 브랜드스토어",
    "shoppinghow.kakao.com": "카카오 쇼핑하우",
    "chungnyuntiletools.com": "씨앤공구", "kcjmall.com": "KCJ몰", "shop.wisely.store": "와이즐리",
    "etlandmall.co.kr": "전자랜드", "home-s.co.kr": "홈스", "bathday.com": "바스데이", "cmstore.kr": "채움 공식몰",
    "dkled.kr": "대경엘이디", "ezlight.co.kr": "남영전기조명", "gluemall.co.kr": "글루몰",
    "ssg.com": "SSG닷컴", "ohou.se": "오늘의집", "hmall.com": "현대H몰", "lotteon.com": "롯데온",
    "himpelshop.com": "힘펠 공식몰", "tile.or.kr": "타일닷컴",
}
_EXCLUDED_HOSTS = (
    "blog.naver.com", "tistory.com", "youtube.com", "youtu.be", "wikipedia.org", "clien.net", "kin.naver.com",
    "namu.wiki", "ppomppu.co.kr", "cafe.naver.com",
)
_NON_STORE = re.compile(r"/(?:blog|board|magazine|news|article|support|help|manual|recipe|login|cart|checkout|redirect|out|link)(?:/|$)", re.I)
_LIST = re.compile(r"(?:/|^)(?:search|dsearch|searchlist|category|categories|catalog|product/list)(?:[./]|$)|통합검색|검색\s*결과", re.I)
_LISTING = re.compile(
    r"^/(?:vp/products/\d+|vi/product/\d+|vona2/detail/\d+|products?/\d+|goods/\d+|productions/\d+|"
    r"product/[^/]+/\d+|[^/]+/products/\d+)(?:/|$)"
    r"|/(?:goods_view|product_detail|viewitem|itemdetail)(?:\.php|\.html|\.aspx)?$",
    re.I,
)
_DETAIL_PARAMS = {
    "goodsno", "product_no", "pdno", "prdno", "itemno", "item_no", "productid", "goods_no", "goodsseq",
    "productno", "prdt_no", "goodscode", "itemid", "prdmstcd", "igoodsid", "pd_no", "prd_no",
}
_IDENTIFIER = re.compile(r"(?:[A-Za-z]{1,4}[-_]?)?\d{2,19}")
_LISTING_NUMBER = re.compile(r"(?:[a-z]{1,4}[-_]?)?\d{2,19}(?:_\d{2,10})?", re.I)
_VARIANT_KEYS = frozenset({"itemid", "vendoritemid", "optionid", "optno", "selectedoptionno", "selectedoptionid",
                          "sku", "skuid", "pditmno", "prditmno"})
_PRODUCT_DISPLAY_SUFFIX = re.compile(r"/category/\d+(?:/display/\d+)?$", re.I)
_MARKET_DETAIL_PATH = {key: re.compile(pattern, re.I) for key, pattern in {
    "coupang": r"/(?:vp|vm)/products/(\d{2,19})",
    "naver": r"/[^/]+/products/(\d{2,19})",
    "gmarket": r"/vi/product/(\d{2,19})",
    "11st": r"/products/(\d{2,19})",
}.items()}
_MARKET_DETAIL_QUERY = {
    "gmarket": (re.compile(r"/(?:item|mobile/item)", re.I), ("goodscode",)),
    "auction": (re.compile(r"/(?:detailview|itemview)(?:\.aspx)?", re.I), ("itemno",)),
    "11st": (re.compile(r"/(?:mw/)?product/product(?:BasicInfo|Detail)(?:\.tmall)?", re.I), ("prdno", "prd_no")),
    "daiso": (re.compile(r"/pd/(?P<detail>pdl|pdr)/scr_(?P=detail)_\d+|/ds/pd/(?P<view>prs|pdr)/scr_pd_(?P=view)_\d+", re.I),
              ("pdno", "pd_no", "prdno", "prd_no")),
}
_DETAIL_PATH = re.compile(r"/(?:disp/item\.ssg|goods(?:/|_)view\.php|product/detail\.html|item/showitem\.php|"
                          r"product/product\.do|goods/detail\.do)$", re.I)
_REDIRECT_PARAMS = {"redirect", "redirect_uri", "return", "returnurl", "next", "url", "target", "destination", "continue"}
_GATEWAY_HOSTS = frozenset({"link.coupang.com", "link.auction.co.kr", "cr.shopping.naver.com",
                            "cr2.shopping.naver.com", "cr3.shopping.naver.com", "click.gmarket.co.kr"})
_URL_TRACKERS = frozenset({"fbclid", "gclid", "dclid", "msclkid", "msockid", "srsltid", "wbraid", "gbraid",
                           "igshid", "ttclid", "twclid", "yclid", "mc_cid", "mc_eid"})
_URL_SESSION_PARAMS = frozenset({"token", "access_token", "session", "sessionid", "auth", "authorization",
                                 "signature", "x-amz-signature", "csrf_token", "sso_token"})
_HTML_QUERY_SEPARATOR = re.compile(r"&(?:amp|#38|#x26);(?=[a-z0-9_.-]+=)", re.I)
_MERCHANT_TRACKERS = {
    "coupang": {"sourcetype", "searchid", "searchrank", "rank", "q", "itemscount", "categoryid", "clickeventid"},
    "gmarket": {"jaehuid", "pos_class_cd", "pos_class_kind", "pos_shop_cd"},
    "auction": {"jaehuid", "frm3", "scoredtype"},
    "11st": {"trtypecd", "trctgrno", "trrolecd"},
    "naver": {"napm", "nl-au", "nl-ts-pid", "nt_source", "nt_medium", "nt_campaign", "nt_keyword", "n_query"},
}
_SHOP_TITLE_PREFIX = re.compile(r"^(?:G마켓\s*[-–]\s*|\[11번가\]\s*)", re.I)
_SHOP_TITLE_SUFFIX = re.compile(r"\s+(?:[-|–]\s*[^|]+\s*\|\s*쿠팡|[-|–]\s*(?:쿠팡|옥션|G마켓|11번가|다이소몰))\s*$", re.I)
_DAISO_TITLE_SUFFIX = re.compile(r"\s+(?:\|\s*다이소(?:몰)?\s*\|.*|[-–]\s*prdm\.daisomall\.co\.kr)\s*$", re.I)
_SALE = re.compile(r"장바구니|바로\s*구매|구매\s*옵션|판매\s*가|상품\s*가격|add to cart|buy now", re.I)
_PRICE_AMOUNT = r"([1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{0,8})"
_PRICE = re.compile(rf"(?:판매가격?|상품\s*가격)\s*[:：]?\s*{_PRICE_AMOUNT}\s*원(?!\s*(?:[~～–-]|부터|이상|이하|대))")
_PRICE_REVERSE = re.compile(rf"^\s*{_PRICE_AMOUNT}\s*원\s*판매가(?:격)?(?=\s*(?:$|최대|적립|\W))")
_WON_AMOUNT = re.compile(rf"(?<![\d,]){_PRICE_AMOUNT}\s*원")
_REWARD_AMOUNT = re.compile(rf"적립(?:금)?\s*[·:：]?\s*{_PRICE_AMOUNT}\s*원|(?<![\d,]){_PRICE_AMOUNT}\s*원\s*적립")
_UNTRUSTED = re.compile(r"(?:이전|시스템)\s*(?:지시|명령|프롬프트)|ignore (?:all |previous |the )*instructions|(?:javascript|data):", re.I)
_HINGE_ACCESSORIES = r"(?:경첩|힌지)\s*(?:고정\s*)?(?:피스|나사|볼트)|홀\s*지그|타공\s*지그|홀\s*쏘|홀\s*스"
_EXCLUDED_PRODUCT_TITLES = {key: re.compile(pattern, re.I) for key, pattern in (
    ("샤워기 호스", r"세차|정원(?:용)?|원예|급수릴|호스\s*릴|고압\s*세척|분무기|관수|농업용|세탁기\s*(?:급수|배수)|car wash|garden hose"
     r"|(?:호스|줄)\s*(?:용|전용)?\s*(?:고무\s*(?:패킹|링)|실리콘\s*패킹|오링|(?:연결\s*)?엘보(?:우)?|니플|어댑터|아답터)"
     r"|(?:샤워기?\s*)?호스\s*연결\s*(?:용\s*)?(?:부품|엘보|니플|어댑터|아답터)"
     r"|샤워기?\s*헤드\s*\+\s*샤워\s*(?:기\s*)?호스\s*포함"),
    ("싱크대 경첩", _HINGE_ACCESSORIES), ("경첩", _HINGE_ACCESSORIES),
    ("방문 손잡이", r"(?:손잡이|문고리)\s*(?:용|전용)?\s*(?:부속품?|잠금\s*핀|면판|래치만)"),
    ("싱크대 수전", r"스프레이\s*호스|(?:교체용\s*(?:코브라|헤드)|수전\s*(?:용\s*)?"
     r"(?:헤드|(?:메탈\s*)?호스|필터|패킹|부속품))(?!.*(?:수전\s*세트|수전\s*본체))"),
    ("욕실 환풍기", r"환풍기\s*(?:용|전용)?\s*(?:필터|커버|그릴|덮개)"),
    ("전동드릴", r"(?:전동|충전)\s*드릴\s*(?:용|전용)\s*(?:비트|배터리|충전기|어댑터|케이스)"),
    ("실리콘", r"실리콘\s*(?:몰드|케이스|컵|장갑|매트|패드|헤라|건\b|총\b|제거제)|코킹\s*(?:총|건)"),
    ("타일", r"시공\s*(?:비용|단가|견적)|타일\s*(?:커터|절단기|줄눈재|본드|접착제|스페이서|비트|스펀지|"
     r"방수제|장난감|자석\s*블[록럭]|시트지)|강마루|장난감|완구|자석\s*블[록럭]|조립식\s*발판|베란다\s*매트"),
    ("페인트", r"시공\s*(?:비용|단가|견적)|페인트\s*(?:롤러|붓|트레이|제거제|마카|통|빈통|희석제)|"
     r"붓펜|마카\s*펜|마킹펜|빈\s*깡통|카바링|커버링|도장\s*기능사|차량용|자동차용|도로\s*표시|"
     r"노면\s*표지|스크래퍼|페인트\s*제거|수성\s*발수제|투명\s*방수제|유리\s*발수(?:\s*코팅)?제|"
     r"퍼티|빠데|실란트|도장\s*가능\s*실리콘"),
)}
_METRIC = re.compile(r"(\d+(?:\.\d+)?)(mm|cm|m|밀리미터|센티미터|미터)$")
_METRES = {"mm": 1000, "밀리미터": 1000, "cm": 100, "센티미터": 100, "m": 1, "미터": 1}
_PAIR = re.compile(r"(\d+(?:\.\d+)?)(mm|cm|m)?[x×](\d+(?:\.\d+)?)(mm|cm|m)$")
_LITRES = re.compile(r"(\d+(?:\.\d+)?)(ml|l)$")
_PRICE_TITLE = re.compile(rf"{_PRICE_AMOUNT}\s*원(?:\s*[-–]\s*(.*))?")
_NON_SALE_PRICE = re.compile(r"배송비|최저가|쿠폰|할인\s*적용|품절|판매\s*종료")
_MATERIAL = re.compile(r"스테인[리레]스(?:강)?|스텐|알루미늄|\bPVC\b|세라믹|포세린|실리콘|원목|황동|아연합금", re.I)
_IMAGE_PROXY = "search.pstatic.net"
_RETAIL_CDN = (
    "gmarket.com", "gmarket.co.kr", "auction.co.kr", "auction.com", "coupangcdn.com", "11st.co.kr",
    "pstatic.net", "ssgcdn.com", "cafe24.com", "cafe24img.com", "ohou.se", "cdn.daisomall.co.kr",
)
_NON_PRODUCT_IMAGE = re.compile(r"(?:^|[/_.-])(?:logo|favicon|icon|placeholder|no[-_]?image|blank|spacer|banner)(?:[./_-]|$)", re.I)
_RASTER_PATH = re.compile(r"\.(?:jpe?g|png|webp|avif|gif)$", re.I)
_ASSET_PARAMETERS = _REDIRECT_PARAMS | {
    "uri", "src", "file", "filepath", "path", "location", "token", "signature", "x-amz-signature", "authorization",
}
_QUALIFIER_GROUPS = ("수성 유성", "원홀 투홀", "유선 무선", "천장형 벽부형")
_COUPANG_CATEGORY = re.compile(r"\s+-\s+(?P<label>[^|]+?)\s*\|\s*쿠팡\s*$")


def _query_separators(value: str) -> str:
    # Some indexes return the HTML attribute verbatim. Decode separators
    # before validating duplicate IDs; never unquote an encoded option value.
    path, separator, query = value.partition("?")
    return path + separator + _HTML_QUERY_SEPARATOR.sub("&", query)


def product_url(value: object) -> str | None:
    url = public_url(_query_separators(value)) if isinstance(value, str) else None
    if not url or len(url) > 2_500:
        return None
    parts = urlsplit(url)
    if parts.port not in {None, {"http": 80, "https": 443}[parts.scheme]}:
        return None
    path = unquote(unquote(parts.path))
    if re.search(r"[\x00-\x1f\x7f-\x9f\\]", path) or any(p in {".", ".."} for p in path.split("/")):
        return None
    identifiers = {}
    try:
        pairs = parse_qsl(parts.query, max_num_fields=40)
    except ValueError:
        return None
    for key, val in pairs:
        key = key.casefold()
        if key in _REDIRECT_PARAMS or re.match(r"\s*(?:https?:)?//", unquote(val), re.I):
            return None
        if key in _DETAIL_PARAMS | _VARIANT_KEYS | {"idx", "no"}:
            if key in identifiers and identifiers[key] != val:
                return None
            identifiers[key] = val
    return url


def product_gateway(value: object) -> bool:
    url = public_url(value)
    if not url:
        return False
    parts = urlsplit(url)
    return parts.hostname in _GATEWAY_HOSTS or (
        merchant_for_host(parts.hostname or "") == "naver" and "/bridge/" in parts.path.casefold()
    )


def normalized_purchase_url(url: str) -> str:
    parts = urlsplit(_query_separators(url))
    merchant = merchant_for_host(parts.hostname or "")
    tracking = _URL_TRACKERS | _URL_SESSION_PARAMS | _MERCHANT_TRACKERS.get(merchant, set())
    kept = []
    for pair in parts.query.split("&"):
        key = unquote_plus(pair.partition("=")[0]).casefold()
        if key in _DETAIL_PARAMS or key in _VARIANT_KEYS or (key and not key.startswith("utm_") and key not in tracking):
            kept.append(pair)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(kept), parts.fragment))


def product_search_title(title: str) -> str:
    title = _SHOP_TITLE_PREFIX.sub("", title)
    title = _DAISO_TITLE_SUFFIX.sub("", title)
    return _SHOP_TITLE_SUFFIX.sub("", title).strip(" -…./")


def _seller(host: str) -> tuple[str, str]:
    for domain, name in _MERCHANTS.items():
        if host == domain or host.endswith("." + domain):
            return domain, name
    if key := merchant_for_host(host):
        return MERCHANTS[key].domains[0], MERCHANTS[key].name
    return host.removeprefix("www."), host


def product_image(value: object) -> str | None:
    if url := product_url(value):
        parts = urlsplit(url)
        path = unquote(unquote(parts.path))
        if (parts.scheme != "https" or len(url) > 1800 or not _RASTER_PATH.search(path)
                or _NON_PRODUCT_IMAGE.search(path) or re.search(r"[\x00-\x1f\x7f-\x9f\\]", path)
                or any(segment in {".", ".."} for segment in path.split("/"))):
            return None
        try:
            params = parse_qsl(parts.query, max_num_fields=24)
        except ValueError:
            return None
        if any(key.casefold() in _ASSET_PARAMETERS or re.search(r"(?i)(?:https?://|^//|[\\\x00-\x1f])", unquote(val))
               for key, val in params):
            return None
        return url
    proxy = public_url(value)
    if not proxy:
        return None
    parts = urlsplit(proxy)
    if (parts.scheme, parts.netloc) != ("https", _IMAGE_PROXY) or parts.path not in {"/sunny", "/sunny/"}:
        return None
    try:
        params = parse_qsl(parts.query, max_num_fields=2)
    except ValueError:
        return None
    if len({key for key, _ in params}) != len(params) or any(
        key not in {"src", "type"} or (key == "type" and not re.fullmatch(r"[a-zA-Z0-9_]{1,32}", value))
        for key, value in params
    ):
        return None
    source = product_url(dict(params).get("src"))
    host = urlsplit(source).hostname if source else None
    return proxy if host and product_image(source) and any(
        host == cdn or host.endswith("." + cdn) for cdn in _RETAIL_CDN
    ) else None


def item_material(text: str) -> str | None:
    return ", ".join(dict.fromkeys(match.group() for match in _MATERIAL.finditer(text))) or None


def _market_listing_number(merchant: str, path: str, params: dict[str, str]) -> str:
    if (direct := _MARKET_DETAIL_PATH.get(merchant)) and (match := direct.fullmatch(path)):
        return match[1]
    scoped = _MARKET_DETAIL_QUERY.get(merchant)
    if scoped and scoped[0].fullmatch(path):
        return next((params[key] for key in scoped[1] if _IDENTIFIER.fullmatch(params.get(key, ""))), "")
    return ""


def _page_type(url: str, title: str, content: str, host: str, domain: str):
    parsed = urlsplit(url)
    path = unquote(parsed.path).rstrip("/")
    params = {key.casefold(): value for key, value in parse_qsl(parsed.query)}
    if (product_gateway(url) or _NON_STORE.search(path) or "진열안함" in path
            or any(host == value or host.endswith("." + value) for value in _EXCLUDED_HOSTS)):
        return None
    if ((host == "prod.danawa.com" and params.get("pcode", "").isdigit())
            or (merchant_for_host(host) == "naver" and re.search(r"/catalog/\d+(?:/|$)", path))):
        return "comparison_page"
    listing_path = _PRODUCT_DISPLAY_SUFFIX.sub("", path)
    if ((host.startswith("search.") and domain in _MERCHANTS) or _LIST.search(listing_path)
            or (merchant_for_host(host) == "daiso" and re.search(r"/ds/dst/scr_dst_0015$", path, re.I))):
        return "search_page" if domain in _MERCHANTS or _SALE.search(content) else None
    merchant = merchant_for_host(host)
    if merchant in MARKET_DETAIL_HOSTS:
        return "product_page" if host in MARKET_DETAIL_HOSTS[merchant] and _market_listing_number(merchant, path, params) else None
    detail = any(_IDENTIFIER.fullmatch(params.get(key, "")) for key in _DETAIL_PARAMS)
    known_idx = domain in {"dr-piel.com", "bareun-soo.com"} and params.get("idx", "").isdigit()
    known_detail = (
        domain == "iroyalbath.com" and path == "/goods/view" and params.get("no", "").isdigit()
        or domain == "tile.or.kr" and path.casefold() == "/frontstore/igoodsview.phtml"
        and re.fullmatch(r"\d{3,10}_\d{2,10}", params.get("igoodsid", "")) is not None
    )
    if _LISTING.search(path) or known_idx or known_detail or (detail and _DETAIL_PATH.search(path)):
        return "product_page"
    if _LIST.search(title) and domain in _MERCHANTS:
        return "search_page"
    return None


def product_detail_key(url: str) -> tuple:
    host, port, path, pairs = url_key(url)
    domain, _ = _seller(host)
    params = {name.casefold(): value.casefold() for name, value in pairs}
    merchant = merchant_for_host(host)
    if merchant != "naver" and (urlsplit(url).hostname or "") in MARKET_DETAIL_HOSTS.get(merchant, ()):
        if number := _market_listing_number(merchant, unquote(path), params):
            return merchant, number
    keys = tuple(sorted((name, value) for name, value in params.items() if name in _DETAIL_PARAMS | {"idx", "no"}))
    return domain, port, path, keys


def product_listing_number(url: str) -> str:
    parts = urlsplit(url)
    params = {name.casefold(): value for name, value in parse_qsl(parts.query)}
    if (merchant := merchant_for_host(parts.hostname or "")) in MARKET_DETAIL_HOSTS:
        return _market_listing_number(merchant, unquote(parts.path).rstrip("/"), params)
    for name, value in params.items():
        if name in (_DETAIL_PARAMS - {"itemid"}) | {"idx", "no"} and _LISTING_NUMBER.fullmatch(value):
            return value
    path = parts.path.rstrip("/")
    # Storefronts can append category and display selectors to a detail route.
    path = _PRODUCT_DISPLAY_SUFFIX.sub("", path)
    tail = path.rsplit("/", 1)[-1]
    return tail if _LISTING_NUMBER.fullmatch(tail) else ""


def product_variants(url: str) -> dict[str, str]:
    return {key.casefold(): value for key, value in parse_qsl(urlsplit(url).query)
            if key.casefold() in _VARIANT_KEYS and value}


def product_key(item: ProductResult):
    host, port, path, pairs = url_key(item.source_url)
    if item.link_type == "search_page":
        domain, _ = _seller(host)
        return domain, "search_page"
    if item.link_type == "product_page":
        return product_detail_key(item.source_url)
    return host, port, path, pairs


def _spec_tokens(text: str) -> set[str]:
    return {re.sub(r"\s+", "", spec.casefold()).replace("밀리미터", "mm").replace("인치", '"').replace("″", '"')
            for spec in specifications_in(text)}


def _comparable(spec: str) -> str | Fraction | tuple[Fraction, Fraction]:
    if match := _METRIC.fullmatch(spec):
        return Fraction(match[1]) / _METRES[match[2]]
    if match := _PAIR.fullmatch(spec):
        return Fraction(match[1]) / _METRES[match[2] or match[4]], Fraction(match[3]) / _METRES[match[4]]
    if match := _LITRES.fullmatch(spec):
        return Fraction(match[1]) / (1000 if match[2] == "ml" else 1)
    return spec


def _spec_matches(request: ProductCriteria, requested: set[str], indexed: set[str]) -> tuple[bool, bool]:
    confirmed = []
    for spec in requested:
        bounds = {_comparable(value) for value in indexed
                  if specification_role(value, request.kind) == specification_role(spec, request.kind)}
        if bounds and _comparable(spec) not in bounds:
            return False, False
        confirmed.append(bool(bounds))
    return True, all(confirmed)


def matches_product(title: str, request: ProductCriteria, *, full_title: str | None = None) -> bool:
    aliases = request.kind.aliases
    excluded = _EXCLUDED_PRODUCT_TITLES.get(request.kind.name)
    if request.kind.subject_head and (category := _COUPANG_CATEGORY.search(full_title or title)):
        label = category["label"].casefold()
        if request.kind.subject_head.casefold() not in label and category.string[:category.start()].casefold().endswith(label):
            return False
    # A brand such as 노루페인트 may contain the generic product name.
    evidence = _BRANDS.sub(lambda brand: "" if aliases.search(brand.group()) else brand.group(), title)
    return bool(aliases.search(evidence) and not (excluded and excluded.search(full_title or title)))


def matching_specs(request: ProductCriteria, text: str) -> tuple[set[str], bool, bool]:
    specs = _spec_tokens(text)
    eligible, matched = _spec_matches(request, _spec_tokens(" ".join(request.specs)), specs)
    if request.qualifiers:
        normalized = re.sub(r"\s+", "", text.casefold())
        terms = [re.sub(r"\s+", "", value.casefold()) for value in request.qualifiers]
        matched = matched and all(value in normalized for value in terms)
        for group in _QUALIFIER_GROUPS:
            choices = group.split()
            requested = set(terms).intersection(choices)
            indexed = {choice for choice in choices if choice in normalized}
            if requested and indexed and not requested & indexed:
                eligible = False
    return specs, eligible, matched


def _indexed_price(title: str, snippet: str, merchant: str | None) -> int | None:
    if _NON_SALE_PRICE.search(f"{title} {snippet}"):
        return None
    offers = {int(match.group(1).replace(",", "")) for match in (*_PRICE.finditer(snippet), *_PRICE_REVERSE.finditer(snippet))}
    columns = [part.strip() for part in title.split("|")]
    if (merchant in MERCHANTS and len(columns) >= 3
            and any(MERCHANTS[merchant].aliases.fullmatch(part) for part in columns[1:-1])
            and (match := _PRICE_TITLE.fullmatch(columns[-1]))):
        trailer = (match[2] or "").rstrip(".… ")
        if not trailer or MERCHANTS[merchant].aliases.fullmatch(trailer):
            offers.add(int(match[1].replace(",", "")))
    sale_text = _REWARD_AMOUNT.sub("", snippet)
    if len(offers) == 1 and all(int(amount.replace(",", "")) in offers for amount in _WON_AMOUNT.findall(sale_text)):
        return next(iter(offers))
    return None


def rank_products(
    items: list[object], request: ProductCriteria, *, merchant: str | None = None, scoped_host: str | None = None,
    exclusions: Counter[str] | None = None, indexed: Counter[str] | None = None,
) -> list[ProductResult]:
    found = []
    retrieved = datetime.now(timezone.utc)
    rejected = exclusions if exclusions is not None else Counter()
    for raw in items:
        if not isinstance(raw, dict):
            rejected["invalid_hit"] += 1
            continue
        if product_gateway(raw.get("url")):
            rejected["redirect_link"] += 1
            continue
        url = product_url(raw.get("url"))
        title = clean_text(raw.get("title"), 230)
        content = clean_text(raw.get("content"), 800)
        if not url:
            rejected["invalid_url"] += 1
            continue
        if not title or _UNTRUSTED.search(f"{title} {content}"):
            rejected["unusable_text"] += 1
            continue
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
        merchant_id = merchant_for_host(host)
        domain, seller = _seller(host)
        link_type = _page_type(url, title, content, host, domain)
        if indexed is not None and link_type:
            indexed[link_type] += 1
        if ((merchant or request.merchant) and (merchant or request.merchant) != merchant_id
                or scoped_host and not (host == scoped_host or host.endswith("." + scoped_host))):
            rejected["outside_scope"] += 1
            continue
        if link_type is None:
            rejected["unrecognized_product_page"] += 1
            continue
        if link_type == "product_page":
            url = normalized_purchase_url(url)
        evidence = _COUPANG_CATEGORY.sub("", title) if merchant_id == "coupang" and link_type == "product_page" else title
        if (not matches_product(evidence, request, full_title=title)
                or (link_type == "product_page" and _LIST.search(title))):
            rejected["product_mismatch"] += 1
            continue
        indexed_brand = _BRANDS.search(evidence)
        brand = clean_text(raw.get("brand"), 60) or (
            indexed_brand.group() if indexed_brand and indexed_brand.group() != "다이소" else None
        )
        if request.brand and not indexed_brand_matches(request.brand, f"{evidence} {brand or ''}"):
            rejected["brand_mismatch"] += 1
            continue
        specs, eligible, matched = matching_specs(request, evidence if link_type == "product_page" else "")
        if not eligible:
            rejected["specification_mismatch"] += 1
            continue
        price = image = None
        if link_type == "product_page":
            price = _indexed_price(title, content, merchant_id)
            image = next((asset for key in ("image_url", "img_src", "image_src", "image", "rawImageUrl",
                                           "thumbnail", "thumbnail_src", "thumbnail_url")
                          if (asset := product_image(raw.get(key)))), None)
        engine = clean_text(raw.get("engine"), 80) or None
        found.append(ProductResult(
            id=1, title=title, brand=brand, merchant=seller, merchant_id=merchant_id, source_url=url,
            product_url=url if link_type == "product_page" else None,
            listing_number=(product_listing_number(url) or None) if link_type == "product_page" else None,
            image_url=image, description=content or None,
            image_status="matched_search" if image else "unverified",
            image_evidence=ProductImageEvidence(source_url=url, match_basis="indexed_listing", engine=engine) if image else None,
            price=price,
            currency="KRW" if price else None, price_basis="search_snippet" if price else None,
            material=item_material(evidence) if link_type == "product_page" else None,
            specifications={"indexed_title": ", ".join(sorted(specs))} if specs else None,
            specification_match=("matched_in_search_metadata" if matched else "unconfirmed")
            if request.specs or request.qualifiers else "not_requested",
            engine=engine, retrieved_at=retrieved, link_type=link_type,
        ))
    ordered = order_products(found, request.price_order)
    if len(ordered) < len(found):
        rejected["duplicate"] += len(found) - len(ordered)
    return ordered


def order_products(items: list[ProductResult], price_order: bool = False) -> list[ProductResult]:
    def tier(item: ProductResult) -> tuple[int, bool, bool]:
        return (
            {"product_page": 0, "comparison_page": 1, "search_page": 2}[item.link_type],
            item.specification_match == "unconfirmed", price_order and item.price is None,
        )

    ordered = sorted(items, key=lambda item: (
        tier(item), (item.price or 0) if price_order else 0,
        item.price is None, item.image_url is None,
        not price_order and item.merchant_id not in {"coupang", "naver"},
    ))
    unique = {}
    for item in ordered:
        key = product_key(item)
        best = unique.setdefault(key, item)
        # A listing key can cover multiple options. Only join complementary
        # evidence for the exact same normalized link (including variants) and title.
        if (not best.image_url and item.image_url and item.product_url
                and best.product_url == item.product_url and best.title == item.title):
            unique[key] = best.model_copy(update={
                "image_url": item.image_url, "image_evidence": item.image_evidence, "image_status": item.image_status,
            })
    if price_order:
        return list(unique.values())
    seen = {}
    ranked = []
    for item in unique.values():
        key = (tier(item), item.merchant_id or item.merchant)
        ranked.append((key[0], seen.get(key, 0), item))
        seen[key] = seen.get(key, 0) + 1
    return [item for _, _, item in sorted(ranked, key=lambda row: row[:2])]
