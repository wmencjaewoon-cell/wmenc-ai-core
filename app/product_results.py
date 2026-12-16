import re
from datetime import datetime, timezone
from fractions import Fraction
from urllib.parse import parse_qsl, unquote, urlsplit

from app.product_catalog import ProductCriteria, _BRANDS, specification_role, specifications_in
from app.product_merchants import MERCHANTS, merchant_for_host
from app.product_schema import ProductResult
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
}
_EXCLUDED_HOSTS = ("blog.naver.com", "tistory.com", "youtube.com", "youtu.be", "wikipedia.org", "clien.net", "kin.naver.com")
_NON_STORE = re.compile(r"/(?:blog|board|magazine|news|article|support|help|manual|recipe|login|cart|checkout|redirect|out|link)(?:/|$)", re.I)
_LIST = re.compile(r"(?:/|^)(?:search|dsearch|searchlist|category|categories|catalog|product/list)(?:[./]|$)|통합검색|검색결과", re.I)
_LISTING = re.compile(
    r"^/(?:vp/products/\d+|vona2/detail/\d+|products?/\d+|goods/\d+|product/[^/]+/\d+|[^/]+/products/\d+)(?:/|$)"
    r"|/(?:goods_view|product_detail|viewitem|itemdetail)(?:\.php|\.html|\.aspx)?$",
    re.I,
)
_DETAIL_PARAMS = {"goodsno", "product_no", "pdno", "itemno", "productid", "goods_no", "goodsseq", "productno", "prdt_no", "goodscode", "itemid"}
_REDIRECT_PARAMS = {"redirect", "redirect_uri", "return", "returnurl", "next", "url", "target", "destination", "continue"}
_SALE = re.compile(r"장바구니|바로\s*구매|구매\s*옵션|판매\s*가|상품\s*가격|add to cart|buy now", re.I)
_PRICE = re.compile(r"(?:판매가|판매가격|상품가격)\s*[:：]?\s*([1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{0,8})\s*원(?!\s*(?:[~～–-]|부터|이상|이하|대))")
_UNTRUSTED = re.compile(r"(?:이전|시스템)\s*(?:지시|명령|프롬프트)|ignore (?:all |previous |the )*instructions|(?:javascript|data):", re.I)
_OTHER_HOSE_USE = re.compile(
    r"세차|정원(?:용)?|원예|급수릴|호스\s*릴|고압\s*세척|분무기|관수|농업용|세탁기\s*(?:급수|배수)|car wash|garden hose",
    re.I,
)
_METRIC = re.compile(r"(\d+(?:\.\d+)?)(mm|cm|m|밀리미터|센티미터|미터)$")
_METRES = {"mm": 1000, "밀리미터": 1000, "cm": 100, "센티미터": 100, "m": 1, "미터": 1}
_PRICE_TITLE = re.compile(r"\|\s*([1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{0,8})\s*원\s*$")


def product_url(value: object) -> str | None:
    url = public_url(value)
    if not url:
        return None
    parts = urlsplit(url)
    if parts.port not in {None, {"http": 80, "https": 443}[parts.scheme]}:
        return None
    if any(key.casefold() in _REDIRECT_PARAMS or re.match(r"\s*(?:https?:)?//", unquote(val), re.I)
           for key, val in parse_qsl(parts.query)):
        return None
    return url


def _seller(host: str) -> tuple[str, str]:
    for domain, name in _MERCHANTS.items():
        if host == domain or host.endswith("." + domain):
            return domain, name
    if key := merchant_for_host(host):
        return MERCHANTS[key].domains[0], MERCHANTS[key].name
    return host.removeprefix("www."), host


def _page_type(url: str, title: str, content: str, host: str, domain: str):
    parsed = urlsplit(url)
    path = unquote(parsed.path).rstrip("/")
    params = {key.casefold(): value for key, value in parse_qsl(parsed.query)}
    if _NON_STORE.search(path) or "진열안함" in path or any(host == value or host.endswith("." + value) for value in _EXCLUDED_HOSTS):
        return None
    if ((host == "prod.danawa.com" and params.get("pcode", "").isdigit())
            or (merchant_for_host(host) == "naver" and re.search(r"/catalog/\d+(?:/|$)", path))):
        return "comparison_page"
    if (host.startswith("search.") and domain in _MERCHANTS) or _LIST.search(path) or _LIST.search(title):
        return "search_page" if domain in _MERCHANTS or _SALE.search(content) else None
    detail = any(params.get(key, "").isdigit() for key in _DETAIL_PARAMS)
    known_idx = domain in {"dr-piel.com", "bareun-soo.com"} and params.get("idx", "").isdigit()
    if _LISTING.search(path) or detail or known_idx:
        return "product_page"
    return None


def product_key(item: ProductResult):
    host, port, path, pairs = url_key(item.source_url)
    domain, _ = _seller(host)
    if item.link_type == "search_page":
        return domain, "search_page"
    if item.link_type == "product_page":
        keys = tuple(pair for pair in pairs if pair[0].casefold() in _DETAIL_PARAMS | {"idx"})
        return domain, port, path, keys
    return host, port, path, pairs


def _spec_tokens(text: str) -> set[str]:
    return {re.sub(r"\s+", "", spec.casefold()).replace("밀리미터", "mm").replace("인치", '"').replace("″", '"')
            for spec in specifications_in(text)}


def _comparable(spec: str) -> str | Fraction:
    if match := _METRIC.fullmatch(spec):
        return Fraction(match[1]) / _METRES[match[2]]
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


def rank_products(items: list[object], request: ProductCriteria) -> list[ProductResult]:
    found = []
    retrieved = datetime.now(timezone.utc)
    kind = request.kind
    requested_specs = _spec_tokens(" ".join(request.specs))
    for raw in items:
        if not isinstance(raw, dict):
            continue
        url = product_url(raw.get("url"))
        title = clean_text(raw.get("title"), 230)
        content = clean_text(raw.get("content"), 800)
        if not url or not title or not kind.aliases.search(title) or _UNTRUSTED.search(f"{title} {content}"):
            continue
        if kind.name == "샤워기 호스":
            if _OTHER_HOSE_USE.search(title) or re.search(
                r"(?:호스|줄)(?:용|\s*전용)?\s*(?:고무\s*(?:패킹|링)|실리콘\s*패킹|오링)", title,
            ):
                continue
        if kind.name == "싱크대 경첩" and re.search(
            r"(?:경첩|힌지)\s*(?:고정\s*)?(?:피스|나사|볼트)|홀\s*지그|타공\s*지그|홀\s*쏘|홀\s*스", title
        ):
            continue
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
        merchant_id = merchant_for_host(host)
        if request.merchant and request.merchant != merchant_id:
            continue
        domain, merchant = _seller(host)
        link_type = _page_type(url, title, content, host, domain)
        if link_type is None:
            continue
        indexed_brand = _BRANDS.search(title)
        brand = clean_text(raw.get("brand"), 60) or (
            indexed_brand.group() if indexed_brand and indexed_brand.group() != "다이소" else None
        )
        if request.brand and request.brand.casefold() not in f"{title} {brand or ''}".casefold():
            continue
        specs = _spec_tokens(title) if link_type == "product_page" else set()
        eligible, matched = _spec_matches(request, requested_specs, specs)
        if not eligible:
            continue
        price = _PRICE.search(content) if link_type == "product_page" and not re.search(r"배송비|최저가|쿠폰|할인\s*적용", content) else None
        if price is None and link_type == "product_page" and host == "prdm.daisomall.co.kr":
            price = _PRICE_TITLE.search(title)
        image = (product_url(raw.get("image_url")) or product_url(raw.get("img_src")) or product_url(raw.get("thumbnail")))
        found.append(ProductResult(
            id=1, title=title, brand=brand, merchant=merchant, merchant_id=merchant_id, source_url=url,
            product_url=url if link_type == "product_page" else None,
            image_url=image if link_type == "product_page" else None, description=content or None,
            price=int(price.group(1).replace(",", "")) if price else None,
            currency="KRW" if price else None, price_basis="search_snippet" if price else None,
            specifications={"indexed_title": ", ".join(sorted(specs))} if specs else None,
            specification_match=("matched_in_search_metadata" if matched else "unconfirmed")
            if requested_specs else "not_requested",
            engine=clean_text(raw.get("engine"), 80) or None, retrieved_at=retrieved, link_type=link_type,
        ))
    return order_products(found, request.price_order)


def order_products(items: list[ProductResult], price_order: bool = False) -> list[ProductResult]:
    def tier(item: ProductResult) -> tuple[int, bool, bool]:
        return (
            {"product_page": 0, "comparison_page": 1, "search_page": 2}[item.link_type],
            item.specification_match == "unconfirmed", price_order and item.price is None,
        )

    ordered = sorted(items, key=lambda item: (
        tier(item), (item.price or 0) if price_order else 0,
        not price_order and item.merchant_id not in {"coupang", "naver"}, item.image_url is None,
    ))
    unique = {}
    for item in ordered:
        unique.setdefault(product_key(item), item)
    if price_order:
        return list(unique.values())
    seen = {}
    ranked = []
    for item in unique.values():
        key = (tier(item), item.merchant_id or item.merchant)
        ranked.append((key[0], seen.get(key, 0), item))
        seen[key] = seen.get(key, 0) + 1
    return [item for _, _, item in sorted(ranked, key=lambda row: row[:2])]
