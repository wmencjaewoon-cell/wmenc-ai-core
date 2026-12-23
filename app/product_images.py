import asyncio
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.errors import ApiError
from app.product_catalog import ProductCriteria, _BRANDS, indexed_brand_matches, product_model_codes, specifications_in
from app.product_image_assets import PublicProductImageAssets, approved_image_asset, image_key
from app.product_merchants import manufacturer_for_host
from app.product_results import (
    _DETAIL_PARAMS, _VARIANT_KEYS, _page_type, _seller, item_material, matching_specs, matches_product,
    product_detail_key, product_search_title, product_url, product_variants,
)
from app.product_schema import ProductImageEvidence, ProductImageStatus, ProductResult
from app.search_query import MAX_QUERY_LENGTH, validate_public_query
from app.search_results import clean_text, url_key
from app.searxng import SearXNGClient

_IMAGE_ENGINES = ("naver images", "bing images", "google cse images")
_RESTRICTED = {"robots_access_denied", "robots_disallowed", "robots_unavailable", "asset_access_denied"}
_PACK_SIZE = re.compile(r"(?<![\d.])(\d{1,4})\s*(개(?:입)?|장|본|박스|세트|ea\b|p\b)", re.I)
_COLOR = re.compile(r"오프화이트|화이트|흰색|백색|아이보리|검정색?|블랙|그레이|회색|실버|은색|골드|금색|"
                    r"무광|유광|주광색|주백색|전구색", re.I)
_COLORS = {"흰색": "화이트", "백색": "화이트", "검정": "블랙", "검정색": "블랙",
           "회색": "그레이", "은색": "실버", "금색": "골드"}
_FINISH = {"무광", "유광"}
_BULB_COLOR = {"주광색", "주백색", "전구색"}
_STEEL = re.compile(r"스테인[리레]스(?:강)?|스텐")


def _query(item: ProductResult, request: ProductCriteria) -> str:
    title = product_search_title(item.title)
    parts = (item.brand or request.brand, item.material, *request.specs, *request.qualifiers)
    conditions = [part for part in dict.fromkeys(parts) if part and part.casefold() not in title.casefold()]
    suffix = " ".join(conditions)
    limit = MAX_QUERY_LENGTH - len(suffix) - 1
    terms = " ".join(part for part in (title[:max(1, limit)].rstrip(), suffix) if part)
    return validate_public_query(terms)


def _pack_sizes(text: str) -> set[tuple[int, str]]:
    return {(int(count), "개" if unit.casefold() in {"개", "개입", "ea", "p"} else unit)
            for count, unit in _PACK_SIZE.findall(text)}


def _item_specs(item: ProductResult, request: ProductCriteria) -> ProductCriteria:
    return replace(request, specs=tuple(dict.fromkeys((*request.specs, *specifications_in(item.title)))))


def _materials(text: str) -> set[str]:
    return set(_STEEL.sub("스텐", item_material(text) or "").casefold().split(", ")) - {""}


def _colors(text: str) -> set[str]:
    return {_COLORS.get(color, color) for color in _COLOR.findall(text)}


def _conflicting_options(item: ProductResult, candidate: str, request: ProductCriteria) -> bool:
    left_models, right_models = product_model_codes(item.title), product_model_codes(candidate)
    if left_models and right_models and not left_models & right_models:
        return True
    indexed_brand = _BRANDS.search(candidate)
    if item.brand and indexed_brand and not indexed_brand_matches(item.brand, candidate):
        return True
    _, eligible, _ = matching_specs(_item_specs(item, request), candidate)
    if not eligible:
        return True
    left_packs, right_packs = _pack_sizes(item.title), _pack_sizes(candidate)
    if left_packs and right_packs and left_packs != right_packs:
        return True
    ours, theirs = _colors(item.title), _colors(candidate)
    for group in (_FINISH, _BULB_COLOR, (ours | theirs) - _FINISH - _BULB_COLOR):
        known, indexed = ours & group, theirs & group
        if known and indexed and known != indexed:
            return True
    known_materials = _materials(f"{item.material or ''} {item.title}")
    indexed_materials = _materials(candidate)
    return bool(known_materials and indexed_materials and known_materials.isdisjoint(indexed_materials))


def _source_reference(source: str) -> str:
    parts = urlsplit(source)
    params = [(key, value) for key, value in parse_qsl(parts.query)
              if key.casefold() in _DETAIL_PARAMS | _VARIANT_KEYS | {"idx", "no"}
              and re.fullmatch(r"[\w.-]{1,40}", value, re.ASCII)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), ""))


@dataclass(frozen=True, slots=True)
class ImageMatch:
    url: str
    status: ProductImageStatus
    evidence: ProductImageEvidence


def _asset_candidate(value: object, source: str) -> str | None:
    # An old index may contain an HTTP CDN URL. Only the same HTTPS host and
    # path can enter the robots, DNS, MIME and raster checks. Never fetch HTTP.
    if isinstance(value, str) and value.startswith("http://"):
        if not product_url(value) or urlsplit(value).port is not None:
            return None
        value = "https://" + value[7:]
    return approved_image_asset(value, source)


def _image_match(
    item: ProductResult, request: ProductCriteria, raw: object, checks: Counter[str] | None = None,
) -> ImageMatch | None:
    def reject(reason: str) -> None:
        if checks is not None:
            checks[reason] += 1

    if not isinstance(raw, dict):
        return reject("invalid_hit")
    source = None
    for field in ("source_url", "page_url", "context_url", "url", "source"):
        if url := product_url(raw.get(field)):
            host = urlsplit(url).hostname or ""
            domain, _ = _seller(host)
            if _page_type(url, "", "", host, domain) == "product_page":
                source = url
                break
    if not source:
        return reject("no_detail_source")
    host = urlsplit(source).hostname or ""
    same_listing = product_detail_key(source) == product_detail_key(item.source_url)
    brand = manufacturer_for_host(host)
    if not same_listing and not brand:
        return reject("different_listing")
    title = clean_text(raw.get("title"), 230)
    if not matches_product(title, request):
        return reject("product_mismatch")
    if _conflicting_options(item, title, request):
        return reject("option_mismatch")

    status: ProductImageStatus = "matched_search"
    if same_listing:
        expected, returned = product_variants(item.source_url), product_variants(source)
        if any(returned.get(key) != value for key, value in expected.items()):
            return reject("variant_mismatch")
        if (returned != expected
                and product_search_title(item.title).casefold() != product_search_title(title).casefold()):
            return reject("variant_mismatch")
        basis = "same_product_url" if url_key(source) == url_key(item.source_url) else "same_listing_id"
    else:
        _, eligible, confirmed = matching_specs(_item_specs(item, request), title)
        if (not brand or not indexed_brand_matches(brand, f"{item.brand or ''} {item.title}")
                or not (product_model_codes(item.title) & product_model_codes(title)) or not eligible or not confirmed
                or _pack_sizes(item.title) != _pack_sizes(title)
                or _colors(item.title) != _colors(title)):
            return reject("manufacturer_mismatch")
        basis = "official_brand_model"
        status = "manufacturer_official"
    candidate = next((image for field in ("img_src", "image_url", "image_src", "rawImageUrl", "image",
                                           "thumbnail_src", "thumbnail_url", "thumbnail")
                      if (image := _asset_candidate(raw.get(field), source))), None)
    if not candidate or image_key(candidate) == url_key(source):
        return reject("ineligible_asset")
    return ImageMatch(candidate, status, ProductImageEvidence(
        source_url=_source_reference(source), match_basis=basis, engine=clean_text(raw.get("engine"), 80) or None,
    ))


def distinct_product_images(items: list[ProductResult]) -> list[ProductResult]:
    seen = set()
    output = list(items)
    # Preserve the publisher's image if a later lookup reuses it for another card.
    ordered = sorted(enumerate(items), key=lambda pair: (
        pair[1].image_status not in {"merchant_official", "manufacturer_official"},
        not (pair[1].image_evidence and pair[1].image_evidence.checked_at),
    ))
    for index, item in ordered:
        if item.image_url:
            keys = {image_key(item.image_url)}
            if item._image_digest:
                keys.add(("digest", item._image_digest))
            if seen & keys:
                output[index] = item.model_copy(update={"image_url": None, "image_status": "unverified", "image_evidence": None})
                output[index]._image_digest = None
            else:
                seen.update(keys)
    return output


class ProductImages:
    def __init__(self, client: SearXNGClient) -> None:
        self._client = client
        self._assets = PublicProductImageAssets()
        self._cache: OrderedDict[tuple, tuple[float, ImageMatch | None, str | None]] = OrderedDict()

    async def enrich(
        self, items: list[ProductResult], request: ProductCriteria, budget: float, visible: int,
    ) -> tuple[list[ProductResult], dict[str, int]]:
        items = distinct_product_images(items)
        checks: Counter[str] = Counter()
        limit = self._client.settings.product_image_max_queries
        selected = []
        for i, item in enumerate(items[:visible]):
            if (item.link_type != "product_page" or item.link_status == "removed_or_discontinued"
                    or (item.link_evidence and item.link_evidence.reason in {"different_product", "missing_product_page"})):
                continue
            if item.image_url and not (item.image_evidence and item.image_evidence.match_basis == "indexed_listing"
                                       and not item.image_evidence.checked_at):
                continue
            selected.append(i)
            if len(selected) == limit:
                break
        if not selected:
            return items, {}
        started = monotonic()
        deadline = started + budget
        engines = ()
        if any(not items[i].image_url for i in selected):
            try:
                async with asyncio.timeout(min(.5, budget / 2)):
                    engines = await self._client.enabled_image_engines(_IMAGE_ENGINES)
            except TimeoutError:
                pass
        tasks = {asyncio.create_task(self._find(items[index], request, deadline, checks, engines)): index for index in selected}
        for index in selected:
            if items[index].image_url:
                items[index] = items[index].model_copy(update={
                    "image_url": None, "image_status": "unverified", "image_evidence": None,
                })
        try:
            done, pending = await asyncio.wait(tasks, timeout=max(0, deadline - monotonic()))
            if pending:
                checks["budget_exhausted"] += len(pending)
            for task in done:
                match, digest = task.result()
                if match:
                    index = tasks[task]
                    items[index] = items[index].model_copy(update={
                        "image_url": match.url, "image_status": match.status, "image_evidence": match.evidence,
                    })
                    items[index]._image_digest = digest
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        output = distinct_product_images(items)
        checks["filled"] = sum(bool(output[index].image_url) for index in selected)
        checks["elapsed_ms"] = round((monotonic() - started) * 1000)
        return output, dict(checks)

    async def _find(
        self, item: ProductResult, request: ProductCriteria, deadline: float, checks: Counter[str], engines: tuple[str, ...],
    ) -> tuple[ImageMatch | None, str | None]:
        try:
            query = _query(item, request)
        except ApiError:
            checks["invalid_public_query"] += 1
            return None, None
        key = (product_detail_key(item.source_url), tuple(sorted(product_variants(item.source_url).items())),
               item.image_url, query)
        if (cached := self._cache.get(key)) and cached[0] > monotonic():
            self._cache.move_to_end(key)
            checks["cached"] += 1
            return cached[1:]

        def remember(match: ImageMatch | None, digest: str | None, seconds: int) -> tuple[ImageMatch | None, str | None]:
            self._cache[key] = (monotonic() + seconds, match, digest)
            self._cache.move_to_end(key)
            if len(self._cache) > 256:
                self._cache.popitem(last=False)
            return match, digest

        restricted_hosts = set()
        if item.image_url and item.image_evidence:
            code, direct, digest = await self._assets.verify(item.image_url, item.source_url)
            if direct and digest:
                checks["indexed_verified"] += 1
                evidence = item.image_evidence.model_copy(update={"checked_at": datetime.now(timezone.utc)})
                return remember(ImageMatch(direct, item.image_status, evidence), digest, 600)
            checks[code] += 1
            if code in _RESTRICTED and (origin := approved_image_asset(item.image_url, item.source_url)):
                restricted_hosts.add(urlsplit(origin).hostname)
        remaining = deadline - monotonic()
        if remaining < .15:
            checks["budget_exhausted"] += 1
            return None, None
        try:
            checks["queries"] += 1
            hits, _, failed = await self._client.image_hits(query, min(3.5, remaining), engines=engines)
        except ApiError as error:
            checks[error.detail.code] += 1
            return remember(None, None, 25)
        if failed:
            checks["engine_failure"] += 1
        matches = {}
        checks["image_hits"] += len(hits)
        for hit in hits:
            if match := _image_match(item, request, hit, checks):
                matches.setdefault(image_key(match.url), match)
        if not matches:
            checks["no_product_match"] += 1
            return remember(None, None, 40 if failed else 90)
        ordered = sorted(matches.values(), key=lambda match: (
            {"same_product_url": 0, "same_listing_id": 1, "official_brand_model": 2}[match.evidence.match_basis],
        ))
        for match in ordered[:3]:
            host = urlsplit(match.url).hostname
            if host in restricted_hosts:
                continue
            code, url, digest = await self._assets.verify(match.url, match.evidence.source_url)
            if url and digest:
                evidence = match.evidence.model_copy(update={"checked_at": datetime.now(timezone.utc)})
                return remember(replace(match, url=url, evidence=evidence), digest, 600)
            checks[code] += 1
            if code in _RESTRICTED:
                restricted_hosts.add(host)
        return remember(None, None, 60)
