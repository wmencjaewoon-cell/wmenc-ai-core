import asyncio
import json
import re
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from html.parser import HTMLParser
from time import monotonic
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

from app.product_catalog import ProductCriteria, indexed_brand_matches, product_model_codes, specifications_in
from app.product_merchants import MARKET_DETAIL_HOSTS, manufacturer_for_host
from app.product_results import (
    _DETAIL_PARAMS, _VARIANT_KEYS, _page_type, _seller, matches_product, matching_specs, normalized_purchase_url,
    product_image, product_listing_number, product_url, product_variants,
)
from app.product_schema import ProductImageEvidence, ProductLinkEvidence, ProductLinkStatus, ProductResult
from app.public_http import public_ipv4
from app.search_results import clean_text, url_key

_AGENT = "WMAI-Products/1.0"
_PAGE_HOSTS = frozenset().union(*MARKET_DETAIL_HOSTS.values(), {
    "mall.iroyalbath.com", "dr-piel.com",
    "bathday.com", "jojomall.co.kr", "m.dkled.kr", "dkled.kr", "www.dkled.kr", "www.ezlight.co.kr",
    "chulmin.co.kr", "iveranda.com", "navimro.com", "www.navimro.com", "toolnshop.kr", "kcjmall.com",
    "gluemall.co.kr", "home-s.co.kr", "m.etlandmall.co.kr", "www.ssg.com", "ohou.se", "store.ohou.se", "cmstore.kr",
    "himpelshop.com", "www.himpelshop.com", "www.chulmin.co.kr", "www.tile.or.kr", "m.mall.iroyalbath.com",
})
_PREVIEW_DENIED = re.compile(r"\b(?:nosnippet|noai|noimageindex)\b", re.I)
_CHALLENGE = re.compile(r"(?:verify (?:that )?you are human|(?:access|permission) denied|captcha(?: verification)?|"
                        r"attention required|\b403\s+forbidden\b|접근\s*(?:제한|거부)|권한\s*(?:오류|이\s*없))", re.I)
_DENIAL_MESSAGE = re.compile(
    r"(?:요청하신|요청한|해당|이)\s*페이지(?:에(?:\s*대한)?|의)?\s*"
    r"(?:(?:(?:접근|접속|사용|이용)(?:할)?\s*)?권한(?:이|은)?\s*없|(?:접근|접속|사용|이용)할\s*수\s*없)"
    r"|(?:접근|접속|사용|이용)\s*권한이\s*없습니다|(?:접근|접속)이\s*(?:제한|차단)되었"
    r"|(?:보안\s*문자|자동\s*입력\s*방지)\s*(?:확인|인증)"
    r"|\baccess denied\b|you (?:do not|don't) have permission to access|verify (?:that )?you are human", re.I,
)


_ENDED = re.compile(
    r"(?:판매가?\s*(?:종료|중지)된|삭제된|존재하지\s*않는|등록되지\s*않은)\s*상품(?:입니다|입니다\.)"
    r"|해당\s*상품(?:은|이)\s*(?:판매\s*(?:종료|중지)|삭제)\s*(?:되었|됐|된)", re.I,
)
_HTML_IGNORED = frozenset({"script", "style", "noscript", "template", "svg"})
_PRICE = re.compile(r"(?:[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{0,8})(?:\.0{1,2})?")
_MAX_HTML_BYTES = 600_000


class _ProductHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.meta: dict[str, str] = {}
        self.scripts: list[str] = []
        self._script: list[str] | None = None
        self._in_title = False
        self.title: list[str] = []
        self._ignored = 0
        self.visible: list[str] = []
        self._visible_size = 0

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta":
            key = (values.get("property") or values.get("name") or "").casefold()
            if value := values.get("content"):
                self.meta.setdefault(key, value)
        if tag == "script" and (values.get("type") or "").lower().split(";", 1)[0] == "application/ld+json":
            self._script = []
        if tag == "title":
            self._in_title = True
        if tag in _HTML_IGNORED:
            self._ignored += 1

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)
        if self._in_title:
            self.title.append(data)
        if not self._ignored and self._visible_size < 6_000:
            piece = " ".join(data.split())[:6_000 - self._visible_size]
            if piece:
                self.visible.append(piece)
                self._visible_size += len(piece)

    def handle_endtag(self, tag):
        if tag == "script" and self._script is not None:
            if len(self.scripts) < 12:
                self.scripts.append("".join(self._script))
            self._script = None
        if tag == "title":
            self._in_title = False
        if tag in _HTML_IGNORED and self._ignored:
            self._ignored -= 1


def _access_denied(page: _ProductHTML) -> bool:
    heading = " ".join([*page.title, page.meta.get("og:title", ""), page.meta.get("twitter:title", "")])
    shown = " ".join([heading, *page.visible])
    # Inline tags, non-breaking spaces and zero-width characters can split Korean words.
    compact = re.sub(r"[\s\u200b-\u200d\ufeff]+", "", shown)
    return bool(_CHALLENGE.search(heading) or _DENIAL_MESSAGE.search(shown) or _DENIAL_MESSAGE.search(compact))


def _entities(value: object, depth: int = 0) -> list[dict]:
    if depth >= 5:
        return []
    if isinstance(value, list):
        return [entity for row in value[:40] for entity in _entities(row, depth + 1)]
    if isinstance(value, dict):
        types = value.get("@type")
        if "Product" in (types if isinstance(types, list) else [types]):
            return [value]
        return _entities(value.get("mainEntity"), depth + 1) + _entities(value.get("@graph"), depth + 1)
    return []


def _entity_url(url: str, entity: dict) -> str | None:
    value = entity.get("url") or entity.get("mainEntityOfPage")
    if isinstance(value, dict):
        value = value.get("@id")
    return product_url(urljoin(url, value)) if isinstance(value, str) else None


def _sale_price(offer: object, url: str) -> int | None:
    if not isinstance(offer, dict) or offer.get("@type", "Offer") != "Offer":
        return None
    if offer.get("url"):
        linked = _entity_url(url, offer)
        if not linked or _page_identity(linked) != _page_identity(url):
            return None
    amount = offer.get("price")
    if offer.get("priceCurrency") == "KRW" and isinstance(amount, (str, int, float)) and _PRICE.fullmatch(str(amount).strip()):
        return int(str(amount).strip().replace(",", "").split(".")[0])
    return None


def _discontinued(offers: object) -> bool:
    rows = offers if isinstance(offers, list) else [offers]
    return bool(rows) and all(
        isinstance(row, dict)
        and str(row.get("availability", "")).rstrip("/").rsplit("/", 1)[-1].casefold() == "discontinued"
        for row in rows
    )


def _page_image(product: dict, og: dict[str, str], url: str) -> str | None:
    images = product.get("image")
    candidates = [*(images[:8] if isinstance(images, list) else [images]),
                  og.get("og:image:secure_url"), og.get("og:image"), og.get("og:image:url")]
    if _og_identifies_product(og, url) and (not og.get("twitter:title") or og["twitter:title"] == og.get("og:title")):
        candidates.extend((og.get("twitter:image"), og.get("twitter:image:src")))
    for value in candidates:
        fields = (value.get("contentUrl"), value.get("url"), value.get("@id")) if isinstance(value, dict) else (value,)
        for field in fields:
            if isinstance(field, str) and (image := product_image(urljoin(url, field))):
                return image
    return None


def _og_identifies_product(og: dict[str, str], url: str) -> bool:
    canonical = og.get("og:url")
    pointed = product_url(urljoin(url, canonical)) if canonical else None
    if not pointed or any(product_variants(pointed).get(key) != value for key, value in product_variants(url).items()):
        return False
    if _page_identity(pointed) == _page_identity(url):
        return True
    host = urlsplit(pointed).hostname or ""
    owner = urlsplit(url).hostname or ""
    domain, _ = _seller(host)
    number = product_listing_number(url)
    return (host in _PAGE_HOSTS and owner in _PAGE_HOSTS
            and host.removeprefix("www.").removeprefix("m.") == owner.removeprefix("www.").removeprefix("m.")
            and bool(number) and number == product_listing_number(pointed)
            and _page_type(pointed, "", "", host, domain) == "product_page")


def _image_metadata(image: str, url: str) -> dict:
    manufacturer = manufacturer_for_host(urlsplit(url).hostname or "")
    return {
        "image_url": image,
        "image_status": "manufacturer_official" if manufacturer else "merchant_official",
        "image_evidence": ProductImageEvidence(source_url=url, match_basis="product_page_metadata"),
    }


def _metadata(
    html: str, url: str, result: ProductResult, request: ProductCriteria,
) -> tuple[str, ProductResult | None]:
    parser = _ProductHTML()
    parser.feed(html)
    parser.close()
    page_title = " ".join(parser.title)
    shown = " ".join(parser.visible)
    if _access_denied(parser):
        return "access_denied", None
    if _PREVIEW_DENIED.search(parser.meta.get("robots", "")):
        return "preview_denied", None
    products = []
    for script in parser.scripts:
        try:
            products.extend(_entities(json.loads(script)))
        except (ValueError, RecursionError):
            continue
    identified = [entity for entity in products
                  if (canonical := _entity_url(url, entity)) and _page_identity(canonical) == _page_identity(url)]
    anonymous = [entity for entity in products if not (entity.get("url") or entity.get("mainEntityOfPage"))]
    product = (identified[0] if len(identified) == 1 else anonymous[0]
               if not identified and len(products) == len(anonymous) == 1 else {})
    og = parser.meta
    og_product = og.get("og:type", "").casefold() in {"product", "og:product"} and not products
    og_matches = _og_identifies_product(og, url)
    if _ENDED.search(page_title) or (not identified and not og_product and _ENDED.search(shown)):
        return "product_discontinued", None
    if og_product and og.get("og:url") and not og_matches:
        pointed = product_url(urljoin(url, og["og:url"]))
        if pointed and product_listing_number(pointed) not in {"", product_listing_number(url)}:
            return "different_product", None
        return "page_identity_unconfirmed", None
    if product_variants(url) and not (identified or og_matches):
        return "page_identity_unconfirmed", None
    if not product and not og_product:
        title = clean_text(og.get("og:title"), 230)
        compared = replace(request, specs=tuple(dict.fromkeys((*request.specs, *specifications_in(result.title)))))
        if (og_matches and matches_product(title, request) and matching_specs(compared, title)[1]
                and (not compared.brand or indexed_brand_matches(compared.brand, title))
                and (image := _page_image({}, og, url))):
            return "image_preview_verified", result.model_copy(update=_image_metadata(image, url))
        return "no_structured_product", None
    title = clean_text(product.get("name") or og.get("og:title"), 230)
    if not title:
        return "no_product_title", None
    if not matches_product(title, request):
        return "different_product", None
    indexed_models, page_models = product_model_codes(result.title), product_model_codes(title)
    if indexed_models and page_models and not indexed_models & page_models:
        return "different_product", None
    brand = product.get("brand") or og.get("product:brand")
    if isinstance(brand, dict):
        brand = brand.get("name")
    page_brand = clean_text(brand, 60)
    if result.brand and page_brand and not indexed_brand_matches(result.brand, page_brand):
        return "different_product", None
    brand = page_brand or result.brand
    if request.brand and not indexed_brand_matches(request.brand, f"{title} {brand or ''}"):
        return "different_product", None
    material = clean_text(product.get("material"), 80) or result.material
    compared = replace(request, specs=tuple(dict.fromkeys((*request.specs, *specifications_in(result.title)))))
    specs, compatible, _ = matching_specs(compared, f"{title} {material or ''}")
    if not compatible:
        return "different_product", None
    image_url = _page_image(product, og if og_matches or not og.get("og:url") else {}, url)
    offer = product.get("offers")
    if _discontinued(offer):
        return "product_discontinued", None
    if isinstance(offer, list) and len(offer) == 1:
        offer = offer[0]
    price = _sale_price(offer, url) if product else _sale_price(
        {"price": og.get("product:price:amount"), "priceCurrency": og.get("product:price:currency")}, url,
    )
    specifications = dict(result.specifications or {})
    if specs:
        specifications["product_metadata"] = ", ".join(sorted(specs))
    return "verified", result.model_copy(update={
        "title": title, "brand": brand, "material": material,
        **(_image_metadata(image_url, url) if image_url else {}),
        "specifications": specifications or None,
        "price": price if price is not None else result.price,
        "currency": "KRW" if price is not None else result.currency,
        "price_basis": "provider_metadata" if price is not None else result.price_basis,
        "verification_status": "sale_page_verified", "metadata_source_url": url,
        "metadata_checked_at": datetime.now(timezone.utc),
    })


def _page_identity(url: str) -> tuple:
    host, _, path, pairs = url_key(url)
    params = {key.casefold(): value for key, value in pairs}
    ids = tuple(sorted((key, value if key in _VARIANT_KEYS else value.casefold()) for key, value in params.items()
                       if key in _DETAIL_PARAMS | _VARIANT_KEYS | {"idx", "no"}))
    return host, path.casefold(), ids


def _metadata_url(value: str) -> str | None:
    if not product_url(value) or len(value) > 2000:
        return None
    url = normalized_purchase_url(value)
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in _PAGE_HOSTS:
        return None
    domain, _ = _seller(parts.hostname)
    if _page_type(url, "", "", parts.hostname, domain) != "product_page":
        return None
    params = parse_qsl(parts.query, keep_blank_values=True)
    if any(not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", key) or not re.fullmatch(r"[A-Za-z0-9_.-]{0,64}", value)
           for key, value in params):
        return None
    return urlunsplit(("https", parts.netloc, parts.path, parts.query, ""))


def _with_link_evidence(
    item: ProductResult, status: ProductLinkStatus, reason: str, *, http: int | None = None,
    robots_http: int | None = None, observed: bool = True, hide_detail: bool = False,
) -> ProductResult:
    return item.model_copy(update={
        "link_status": status,
        "link_evidence": ProductLinkEvidence(reason=reason, http_status=http, robots_http_status=robots_http,
                                             checked_at=datetime.now(timezone.utc) if observed else None),
        "product_url": None if hide_detail else item.product_url,
    })


class PublicProductPages:
    def __init__(self) -> None:
        self._slots = asyncio.Semaphore(3)
        self._hosts: dict[str, asyncio.Lock] = {}
        self._robots: dict[str, tuple[float, RobotFileParser | None, str | None, int]] = {}
        self._backoff: dict[str, tuple[float, str]] = {}

    async def enrich(
        self, items: list[ProductResult], request: ProductCriteria, budget: float, limit: int,
    ) -> tuple[list[ProductResult], dict[str, int]]:
        selected = items[:min(limit, 5)]
        tasks = {asyncio.create_task(self._check(item, request)): index for index, item in enumerate(selected)}
        if not tasks:
            return items, {}
        counts: Counter[str] = Counter()
        results = list(items)
        try:
            done, pending = await asyncio.wait(tasks, timeout=budget)
            counts["timeout"] += len(pending)
            for task in pending:
                index = tasks[task]
                results[index] = _with_link_evidence(items[index], "unverified", "check_budget_exhausted", observed=False)
            for task in done:
                code, product = task.result()
                counts[code] += 1
                results[tasks[task]] = product
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return results, dict(+counts)

    async def _check(self, item: ProductResult, request: ProductCriteria) -> tuple[str, ProductResult]:
        url = _metadata_url(item.product_url or item.source_url)
        if url is None:
            return "unsupported_metadata_host", _with_link_evidence(
                item, "search_result_only", "server_check_unsupported", observed=False,
            )
        host = urlsplit(url).hostname
        assert host is not None
        try:
            async with self._hosts.setdefault(host, asyncio.Lock()):
                if (backoff := self._backoff.get(host)) and backoff[0] > monotonic():
                    return backoff[1], _with_link_evidence(item, "access_restricted", "host_backoff", observed=False)
                reason, robots_http = await self._robots_reason(host, url)
                if reason:
                    link_status = "unverified" if reason == "robots_unavailable" else "access_restricted"
                    return reason, _with_link_evidence(item, link_status, reason, robots_http=robots_http or None)
                status, html = await self._get(url, _MAX_HTML_BYTES)
                if status == 200 and html:
                    code, enriched = _metadata(html, url, item, request)
                    if code == "access_denied":
                        self._backoff[host] = (monotonic() + 600, code)
                        return code, _with_link_evidence(item, "access_restricted", "page_access_denied",
                                                          http=status, hide_detail=True)
                    if code == "product_discontinued":
                        return code, _with_link_evidence(item, "removed_or_discontinued", code, http=status,
                                                          hide_detail=True)
                    if code in {"verified", "image_preview_verified"}:
                        return code, _with_link_evidence(enriched or item, "verified", "matching_product_page", http=status)
                    return code, _with_link_evidence(item, "unverified", code, http=status,
                                                      hide_detail=code == "different_product")
                reason = {
                    401: "access_denied", 403: "access_denied", 429: "rate_limited",
                    404: "missing_product_page", 410: "missing_product_page",
                }.get(status, "redirect" if 300 <= status < 400 else "metadata_http_error")
                if reason in {"access_denied", "rate_limited"}:
                    self._backoff[host] = (monotonic() + 600, reason)
                    return reason, _with_link_evidence(item, "access_restricted", reason, http=status, hide_detail=True)
                if status in {404, 410}:
                    link_status = "removed_or_discontinued" if status == 410 else "unverified"
                    return reason, _with_link_evidence(item, link_status, reason, http=status, hide_detail=True)
                return reason, _with_link_evidence(item, "unverified", reason, http=status or None)
        except (TimeoutError, httpx.TimeoutException):
            return "timeout", _with_link_evidence(item, "unverified", "server_timeout")
        except (httpx.HTTPError, OSError, ValueError):
            return "metadata_connection_error", _with_link_evidence(item, "unverified", "server_connection_error")

    async def _robots_reason(self, host: str, url: str) -> tuple[str | None, int]:
        entry = self._robots.get(host)
        if not entry or entry[0] <= monotonic():
            status, text = await self._get(f"https://{host}/robots.txt", 65_536)
            rules = reason = None
            if status == 200 and text is not None and not re.match(r"\s*<", text):
                rules = RobotFileParser()
                rules.parse(text.splitlines())
            elif status not in {404, 410}:
                reason = {401: "robots_access_denied", 403: "robots_access_denied", 429: "robots_rate_limited"}.get(
                    status, "robots_unavailable",
                )
            entry = self._robots[host] = (monotonic() + (3600 if reason is None else 300), rules, reason, status)
        if entry[1] and not entry[1].can_fetch(_AGENT, url):
            return "robots_disallowed", entry[3]
        return entry[2], entry[3]

    async def _get(self, url: str, limit: int) -> tuple[int, str | None]:
        target = httpx.URL(url)
        headers = {"Host": target.host, "User-Agent": _AGENT, "Accept-Encoding": "identity"}
        async with self._slots, asyncio.timeout(2.2):
            address = await public_ipv4(target.host)
            if address is None:
                return 0, None
            async with httpx.AsyncClient(timeout=2.2, trust_env=False, follow_redirects=False) as client:
                async with client.stream("GET", target.copy_with(host=address), headers=headers,
                                         extensions={"sni_hostname": target.host}) as response:
                    status = response.status_code
                    if status != 200:
                        return status, None
                    if _PREVIEW_DENIED.search(response.headers.get("x-robots-tag", "")):
                        return status, "<meta name='robots' content='nosnippet'>"
                    mime = response.headers.get("content-type", "").partition(";")[0].strip().casefold()
                    if target.path != "/robots.txt" and mime and mime not in {"text/html", "application/xhtml+xml"}:
                        return status, None
                    if response.headers.get("content-encoding", "identity").casefold() not in {"", "identity"}:
                        return status, None
                    body = bytearray()
                    async for chunk in response.aiter_raw(chunk_size=8192):
                        body.extend(chunk[:limit - len(body)])
                        if len(body) >= limit:
                            if target.path == "/robots.txt":
                                return status, None
                            break
                    return status, body.decode(response.encoding or "utf-8", errors="replace")
