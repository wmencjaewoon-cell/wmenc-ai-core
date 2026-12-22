import re
from dataclasses import dataclass
from urllib.parse import urlencode


@dataclass(frozen=True, slots=True)
class Merchant:
    name: str
    aliases: re.Pattern[str]
    domains: tuple[str, ...]
    search_page: tuple[str, str] | None = None


MERCHANTS = {
    key: Merchant(name, re.compile(aliases, re.I), domains, search_page)
    for key, name, aliases, domains, search_page in (
        ("coupang", "쿠팡", r"쿠팡|\bcoupang\b", ("coupang.com",), ("https://www.coupang.com/np/search", "q")),
        ("naver", "네이버 쇼핑", r"네이버\s*(?:쇼핑|스마트\s*스토어|플러스\s*스토어)|스마트\s*스토어"
         r"|^네이버(?=\s*에서도?\s*(?:다시\s*)?(?:찾아|검색|추천|보여))",
         ("smartstore.naver.com", "brand.naver.com", "search.shopping.naver.com", "shopping.naver.com", "shopping.live.naver.com"),
         ("https://search.shopping.naver.com/ns/search", "query")),
        ("gmarket", "G마켓", r"G\s*마켓|지마켓|\bgmarket\b", ("gmarket.co.kr",),
         ("https://www.gmarket.co.kr/n/search", "keyword")),
        ("auction", "옥션", r"옥션|\bauction\b", ("auction.co.kr",), ("https://browse.auction.co.kr/search", "keyword")),
        ("11st", "11번가", r"11\s*번가|십일번가|\b11st\b", ("11st.co.kr",),
         ("https://search.11st.co.kr/MW/search", "searchKeyword")),
        ("daiso", "다이소몰", r"다이소(?:몰)?", ("daisomall.co.kr",),
         ("https://www.daisomall.co.kr/ds/dst/SCR_DST_0015", "searchTerm")),
        ("danawa", "다나와", r"다나와|\bdanawa\b", ("danawa.com",), ("https://search.danawa.com/dsearch.php", "query")),
        ("hanssem", "한샘몰", r"한샘몰", ("hanssem.com",), None),
        ("royal", "로얄앤코", r"로얄앤코", ("iroyalbath.com",), None),
        ("dr_piel", "닥터피엘", r"닥터피엘", ("dr-piel.com",), None),
    )
}

MAIN_MARKETPLACES = ("coupang", "naver", "gmarket", "auction", "11st", "daiso")
MARKET_DETAIL_HOSTS = {
    "coupang": frozenset({"www.coupang.com", "m.coupang.com", "coupang.com"}),
    "naver": frozenset({"smartstore.naver.com", "brand.naver.com"}),
    "gmarket": frozenset({"item.gmarket.co.kr", "www.gmarket.co.kr", "m.gmarket.co.kr", "gmarket.co.kr"}),
    "auction": frozenset({"itempage3.auction.co.kr", "itempage.auction.co.kr", "mitem.auction.co.kr", "m.auction.co.kr"}),
    "11st": frozenset({"www.11st.co.kr", "m.11st.co.kr"}),
    "daiso": frozenset({"prdm.daisomall.co.kr", "www.daisomall.co.kr", "m.daisomall.co.kr"}),
}

# These are index search scopes. A path points the index at detail pages.
DETAIL_SCOPES = {
    "coupang": ("www.coupang.com/vp/products",),
    "naver": ("smartstore.naver.com", "brand.naver.com"),
    "gmarket": ("item.gmarket.co.kr",),
    "auction": ("itempage3.auction.co.kr",),
    "11st": ("www.11st.co.kr/products",),
    "daiso": ("prdm.daisomall.co.kr",),
    "danawa": ("prod.danawa.com",),
}

SPECIALIST_SCOPES = {
    "욕실 환풍기": ("himpelshop.com/product",),
    "실리콘": ("gluemall.co.kr/product",),
    "전동드릴": ("navimro.com",),
    "bath": ("mall.iroyalbath.com/goods", "bathday.com/product", "jojomall.co.kr"),
    "plumbing": ("mall.iroyalbath.com/goods", "bathday.com/product"),
    "lighting": ("dkled.kr", "ezlight.co.kr"),
    "electrical": ("dkled.kr",),
    "door": ("chulmin.co.kr", "iveranda.com"),
    "furniture": ("iveranda.com", "chulmin.co.kr"),
    "tools": ("navimro.com", "toolnshop.kr"),
    "tile": ("tile.or.kr", "kcjmall.com"),
    "finish": ("gluemall.co.kr", "cmstore.kr"),
    "paint": ("store.ohou.se/goods",),
}
PRODUCT_SCOPES = frozenset(scope for domains in (*DETAIL_SCOPES.values(), *SPECIALIST_SCOPES.values())
                           for scope in domains)
_MANUFACTURER_SITES = {
    "himpelshop.com": "힘펠",
    "iroyalbath.com": "로얄앤코",
    "dr-piel.com": "닥터피엘",
    "daelimbath.com": "대림바스",
    "bosch-professional.com": "보쉬",
    "noroopaint.com": "노루페인트",
}


def manufacturer_for_host(host: str) -> str | None:
    return next((brand for domain, brand in _MANUFACTURER_SITES.items()
                 if host == domain or host.endswith("." + domain)), None)


def requested_merchant(text: str) -> str | None:
    for key, merchant in MERCHANTS.items():
        if match := merchant.aliases.search(text):
            if key in MAIN_MARKETPLACES or key in {"danawa", "hanssem"}:
                return key
            if re.match(r"\s*(?:에서|몰|공식\s*홈페이지)", text[match.end():]):
                return key
    return None


def merchant_for_host(host: str) -> str | None:
    return next((key for key, merchant in MERCHANTS.items()
                 if any(host == domain or host.endswith("." + domain) for domain in merchant.domains)), None)


def merchant_search_url(key: str, terms: str) -> str | None:
    page = MERCHANTS[key].search_page
    return f"{page[0]}?{urlencode({page[1]: terms})}" if page else None
