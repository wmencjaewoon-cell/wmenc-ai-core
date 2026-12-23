import json
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import httpx

from app.product_catalog import direct_criteria
from app.product_pages import PublicProductPages, _metadata, _metadata_url
from app.product_schema import ProductResult

_URL = "https://himpelshop.com/product/fan/88/category/25/display/1/"
_IMAGE = "https://himpelshop.com/assets/fan.jpg"
_RULES = "User-agent: *\nDisallow:\n"


def candidate(url=_URL):
    return ProductResult(
        id=1, title="욕실 환풍기 모델 C2", merchant="힘펠 공식몰", source_url=url, product_url=url,
        retrieved_at=datetime.now(timezone.utc), link_type="product_page",
    )


def document(**offer):
    linked = {"@type": "Product", "name": "힘펠 욕실 환풍기 90CMH", "url": _URL,
              "brand": {"@type": "Brand", "name": "힘펠"}, "material": "ABS", "image": "/assets/fan.jpg", "offers": offer}
    recommended = {"@type": "Product", "name": "욕실 환풍기", "url": "https://himpelshop.com/product/fan/89/",
                   "offers": {"price": "6000", "priceCurrency": "KRW"}}
    return f'<script type="application/ld+json">{json.dumps({"@graph": [recommended, linked]})}</script>'


class ProductPageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.criteria = direct_criteria("욕실 환풍기")[1][0]
        self.pages = PublicProductPages()

    def test_structured_metadata_uses_only_the_matching_offer_and_keeps_its_source(self):
        started = datetime.now(timezone.utc)
        status, item = _metadata(document(price="25,000.00", priceCurrency="KRW"), _URL, candidate(), self.criteria)
        self.assertEqual(status, "verified")
        self.assertEqual((item.price, item.currency, item.price_basis), (25000, "KRW", "provider_metadata"))
        self.assertEqual((item.brand, item.material, item.image_url), ("힘펠", "ABS", _IMAGE))
        self.assertEqual(item.image_status, "manufacturer_official")
        self.assertEqual(item.image_evidence.match_basis, "product_page_metadata")
        self.assertEqual(item.specifications, {"product_metadata": "90cmh"})
        self.assertIsNone(item.availability)
        self.assertEqual(item.metadata_source_url, _URL)
        self.assertGreaterEqual(item.metadata_checked_at, started)

    def test_aggregate_price_currency_and_preview_restrictions(self):
        for offer in ({"@type": "AggregateOffer", "lowPrice": "25000", "priceCurrency": "KRW"},
                      {"price": "25", "priceCurrency": "USD"}, {"price": "25000"}):
            _, item = _metadata(document(**offer), _URL, candidate(), self.criteria)
            self.assertIsNone(item.price)
            self.assertIsNone(item.price_basis)
        restricted = '<meta name="robots" content="nosnippet">' + document(price=25000, priceCurrency="KRW")
        self.assertEqual(_metadata(restricted, _URL, candidate(), self.criteria), ("preview_denied", None))

    def test_another_offer_url_cannot_set_the_selected_listings_price(self):
        for offer_url, expected in (
            (_URL, 25000),
            (_URL.replace("/88/", "/89/"), None),
            (_URL + "?optionId=AB-4", None),
        ):
            with self.subTest(url=offer_url):
                status, row = _metadata(document(price=25000, priceCurrency="KRW", url=offer_url), _URL, candidate(), self.criteria)
                self.assertEqual(status, "verified")
                self.assertEqual(row.price, expected)

    def test_website_preview_uses_its_canonical_product_and_does_not_upgrade_price_evidence(self):
        html = ('<meta property="og:type" content="website">'
                '<meta property="og:title" content="힘펠 욕실 환풍기 C2">'
                '<meta property="og:url" content="https://himpelshop.com/product/fan/88/">'
                '<meta property="og:image:secure_url" content="/assets/fan.jpg">')
        status, item = _metadata(html, _URL, candidate(), self.criteria)
        self.assertEqual(status, "image_preview_verified")
        self.assertEqual(item.image_url, _IMAGE)
        self.assertEqual(item.verification_status, "search_result_only")
        self.assertIsNone(item.price)
        mismatch = html.replace("/fan/88/", "/fan/89/")
        self.assertEqual(_metadata(mismatch, _URL, candidate(), self.criteria), ("no_structured_product", None))

    async def test_robots_and_access_denied_prevent_followup_http_requests(self):
        with patch.object(self.pages, "_get", new=AsyncMock(return_value=(200, "User-agent: *\nDisallow: /product/"))):
            results, checked = await self.pages.enrich([candidate()], self.criteria, 1, 5)
            self.assertEqual(checked, {"robots_disallowed": 1})
            self.assertEqual(results[0].verification_status, "search_result_only")
            self.assertEqual(results[0].link_status, "access_restricted")
            self.assertEqual(results[0].link_evidence.robots_http_status, 200)
            self.assertEqual(results[0].product_url, _URL)
            self.pages._get.assert_awaited_once_with("https://himpelshop.com/robots.txt", 65_536)

        pages = PublicProductPages()
        with patch.object(pages, "_get", new=AsyncMock(side_effect=[(200, _RULES), (403, None)])):
            results, checked = await pages.enrich([candidate(), candidate(_URL.replace("/88/", "/89/"))], self.criteria, 1, 5)
            self.assertEqual(checked, {"access_denied": 2})
            self.assertEqual(len(results), 2)
            self.assertEqual([row.link_evidence.http_status for row in results], [403, None])
            self.assertEqual(results[1].link_evidence.reason, "host_backoff")
            self.assertEqual(results[1].product_url, _URL.replace("/88/", "/89/"))
            self.assertEqual(pages._get.await_count, 2)

    async def test_unknown_host_private_resolution_and_redirects_are_never_requested(self):
        with patch("app.product_pages.public_ipv4", new=AsyncMock(return_value=None)) as resolve:
            results, checked = await self.pages.enrich(
                [candidate("https://other-shop.example.com/product/fan/88/"), candidate()], self.criteria, 1, 5,
            )
            self.assertEqual(checked, {"unsupported_metadata_host": 1, "robots_unavailable": 1})
            self.assertEqual(len(results), 2)
            resolve.assert_awaited_once_with("himpelshop.com")

        pages = PublicProductPages()
        actual = httpx.AsyncClient
        visited = []

        def response(request):
            visited.append(request.url)
            self.assertEqual(request.url.host, "8.8.8.8")
            self.assertEqual(request.headers["Host"], "himpelshop.com")
            self.assertEqual(request.extensions["sni_hostname"], "himpelshop.com")
            if request.url.path == "/robots.txt":
                return httpx.Response(200, stream=httpx.ByteStream(_RULES.encode()))
            self.assertNotIn("token", request.url.params)
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/private"})

        with (patch("app.product_pages.public_ipv4", new=AsyncMock(return_value="8.8.8.8")),
              patch("app.product_pages.httpx.AsyncClient", side_effect=lambda **kwargs:
                    actual(transport=httpx.MockTransport(response), **kwargs))):
            _, checked = await pages.enrich([candidate(_URL + "?token=example")], self.criteria, 1, 5)
        self.assertEqual(checked, {"redirect": 1})
        self.assertEqual(len(visited), 2)

    async def test_not_found_hides_the_detail_action_and_timeout_preserves_the_candidate(self):
        with patch.object(self.pages, "_get", new=AsyncMock(side_effect=[(200, _RULES), (404, None), TimeoutError])):
            second = candidate(_URL.replace("/88/", "/89/"))
            items, checked = await self.pages.enrich([candidate(), second], self.criteria, 1, 5)
        self.assertEqual(len(items), 2)
        self.assertIsNone(items[0].product_url)
        self.assertEqual((items[0].link_status, items[0].link_evidence.http_status), ("unverified", 404))
        self.assertEqual(items[1].product_url, second.product_url)
        self.assertEqual(items[1].link_evidence.reason, "server_timeout")
        self.assertEqual(checked, {"missing_product_page": 1, "timeout": 1})

    def test_server_checks_the_cleaned_market_url_with_the_exact_option(self):
        clean = "https://www.coupang.com/vp/products/123456?itemId=5432&vendorItemId=8765&optionId=AA%2D27"
        self.assertEqual(_metadata_url(clean + "&utm_source=engine&token=stub"), clean)
        escaped = clean.replace("&", "&amp;") + "&#38;sourceType=srp"
        self.assertEqual(_metadata_url(escaped), clean)
        self.assertIsNone(_metadata_url(escaped + "&amp;itemId=9999"))
        self.assertIsNone(_metadata_url(escaped + "&amp;redirect=private"))

    def test_denial_markup_overrides_stale_product_metadata_but_ignores_javascript(self):
        valid = document(price=25000, priceCurrency="KRW")
        for markup in (
            "<p>요청하신 페<span>이지</span>의 사&#8203;용&nbsp;권한이 없습니<span>다.</span></p>",
            '<meta property="og:title" content="이 페이지에 대한 접근 권한이 없습니다.">',
            "<h2>해당 페이지에 접근할 수 없습니다.</h2>",
            "<title>403 Forbidden</title>",
        ):
            self.assertEqual(_metadata(markup + valid, _URL, candidate(), self.criteria), ("access_denied", None))
        js = "<script>var error='요청하신 페이지의 사용권한이 없습니다.'</script>"
        self.assertEqual(_metadata(js + valid, _URL, candidate(), self.criteria)[0], "verified")

    def test_image_metadata_falls_back_only_on_the_matching_product(self):
        html = (f'<meta property="og:url" content="{_URL}"><meta property="og:title" content="욕실 환풍기 C2">'
                f'<meta property="og:type" content="product"><meta name="twitter:image" content="{_IMAGE}">')
        _, item = _metadata(html, _URL, candidate(), self.criteria)
        self.assertEqual(item.image_url, _IMAGE)
        self.assertIsNone(_metadata(html.replace("/88/", "/89/"), _URL, candidate(), self.criteria)[1])
        fallback = document().replace('"/assets/fan.jpg"', '{"contentUrl":"javascript:bad","url":"/assets/fan.jpg"}')
        self.assertEqual(_metadata(fallback, _URL, candidate(), self.criteria)[1].image_url, _IMAGE)

    async def test_direct_http_denial_removes_detail_action_and_preserves_evidence(self):
        for status in (401, 403, 429):
            pages = PublicProductPages()
            with patch.object(pages, "_get", new=AsyncMock(side_effect=[(200, _RULES), (status, None)])):
                (item,), _ = await pages.enrich([candidate()], self.criteria, 1, 5)
            self.assertEqual((item.link_status, item.link_evidence.http_status), ("access_restricted", status))
            self.assertEqual(item.source_url, _URL)
            self.assertIsNone(item.product_url)
            self.assertIsNone(item.preferred_url)

    async def test_http_200_access_denial_is_not_reported_as_a_product_page(self):
        html = ("<html><title>쇼핑몰</title><body><p>요청하신 페이지의 사용권한이 없습니다.</p>"
                + document(price=25000, priceCurrency="KRW") + "</body></html>")
        original = candidate().model_copy(update={"image_url": _IMAGE})
        with patch.object(self.pages, "_get", new=AsyncMock(side_effect=[(200, _RULES), (200, html)])):
            (item,), checked = await self.pages.enrich([original], self.criteria, 1, 5)
        self.assertEqual(checked, {"access_denied": 1})
        self.assertEqual((item.link_status, item.link_evidence.http_status), ("access_restricted", 200))
        self.assertEqual(item.link_evidence.reason, "page_access_denied")
        self.assertIsNone(item.product_url)
        self.assertIsNone(item.price)
        self.assertEqual(item.image_url, _IMAGE)

    async def test_end_of_sale_markup_and_http_410_hide_detail_without_erasing_the_result(self):
        for response in ((410, None), (200, "<title>판매가 종료된 상품입니다.</title>"),
                         (200, document(availability="https://schema.org/Discontinued"))):
            pages = PublicProductPages()
            with patch.object(pages, "_get", new=AsyncMock(side_effect=[(200, _RULES), response])):
                (item,), _ = await pages.enrich([candidate()], self.criteria, 1, 5)
            self.assertEqual(item.link_status, "removed_or_discontinued")
            self.assertIsNone(item.product_url)
            self.assertEqual(item.source_url, _URL)

    async def test_http_200_requires_matching_product_evidence(self):
        valid = document(price=25000, priceCurrency="KRW")
        for html, expected in (
            (valid, "verified"),
            (document(availability="https://schema.org/OutOfStock"), "verified"),
            ("<title>욕실 환풍기 검색 결과</title>", "unverified"),
            (valid.replace("90CMH", "20CMH"), "unverified"),
            ("<script>var help = '판매가 종료된 상품입니다.';</script>" + valid, "verified"),
        ):
            pages = PublicProductPages()
            original = candidate().model_copy(update={"title": "힘펠 욕실 환풍기 90CMH"})
            with patch.object(pages, "_get", new=AsyncMock(side_effect=[(200, _RULES), (200, html)])):
                (item,), _ = await pages.enrich([original], self.criteria, 1, 5)
            self.assertEqual((item.link_status, item.link_evidence.http_status), (expected, 200))

    async def test_option_link_stays_available_when_the_page_only_identifies_the_base_product(self):
        base = "https://www.coupang.com/vp/products/123456"
        exact = f"{base}?optionId=AB-7"
        for target, expected in ((base, "unverified"), (f"{base}?optionId=ab-7", "unverified"), (exact, "verified")):
            pages = PublicProductPages()
            html = ('<meta property="og:type" content="product"><meta property="og:title" content="욕실 환풍기 C2">'
                    f'<meta property="og:url" content="{target}">')
            with patch.object(pages, "_get", new=AsyncMock(side_effect=[(200, _RULES), (200, html)])):
                (item,), _ = await pages.enrich([candidate(exact)], self.criteria, 1, 5)
            self.assertEqual((item.link_status, item.product_url), (expected, exact))
            if expected == "unverified":
                self.assertEqual(item.link_evidence.reason, "page_identity_unconfirmed")
